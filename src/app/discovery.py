"""Browse what is out there: provider charts, people and cross-type search."""

import logging
from concurrent.futures import ThreadPoolExecutor

from requests import RequestException

from app import config, helpers
from app.models import MediaTypes, Status
from app.providers import igdb, mal, services, tmdb

logger = logging.getLogger(__name__)

# results shown per media type when searching every type at once
SEARCH_ALL_LIMIT = 12
SEARCH_ALL_WORKERS = 6


def get_charts(user):
    """Return the browsable charts as {media_type: {category: label}}.

    Only media types the user has enabled and a provider has charts for.
    """
    available = {
        MediaTypes.MOVIE.value: {
            key: label
            for key, (label, _) in tmdb.DISCOVER_CATEGORIES[
                MediaTypes.MOVIE.value
            ].items()
        },
        MediaTypes.TV.value: {
            key: label
            for key, (label, _) in tmdb.DISCOVER_CATEGORIES[MediaTypes.TV.value].items()
        },
        MediaTypes.ANIME.value: mal.DISCOVER_CATEGORIES[MediaTypes.ANIME.value],
        MediaTypes.MANGA.value: mal.DISCOVER_CATEGORIES[MediaTypes.MANGA.value],
        MediaTypes.GAME.value: igdb.DISCOVER_CATEGORIES,
    }
    enabled = user.get_enabled_media_types()
    return {
        media_type: categories
        for media_type, categories in available.items()
        if media_type in enabled
    }


def get_chart(media_type, category, page):
    """Return one page of a provider chart."""
    if media_type in (MediaTypes.MOVIE.value, MediaTypes.TV.value):
        return tmdb.discover(media_type, category, page)
    if media_type in (MediaTypes.ANIME.value, MediaTypes.MANGA.value):
        return mal.discover(media_type, category, page)
    return igdb.discover(category, page)


def search_providers(user, query):
    """Fetch each enabled type in parallel before any user-specific enrichment."""
    media_types = [
        media_type
        for media_type in user.get_enabled_media_types()
        if media_type != MediaTypes.SEASON.value
    ]

    def search_one(media_type):
        source = config.get_default_source_name(media_type).value
        try:
            return services.search(media_type, query, 1, source), None
        except services.ProviderAPIError as error:
            logger.warning("Search failed for %s: %s", media_type, error)
            return None, str(error)
        except RequestException:
            return None, "The search provider is unavailable."

    with ThreadPoolExecutor(max_workers=SEARCH_ALL_WORKERS) as executor:
        responses = list(executor.map(search_one, media_types))
    return zip(media_types, responses, strict=True)


def search_all(request, query):
    """Return one enriched section per type, preserving partial results."""
    sections = []
    for media_type, (data, error) in search_providers(request.user, query):
        results = (data or {}).get("results", [])[:SEARCH_ALL_LIMIT]
        if results:
            results = helpers.enrich_items_with_user_data(request, results, "search")
        sections.append(
            {
                "media_type": media_type,
                "results": results,
                "total_results": (data or {}).get("total_results", 0),
                "error": error,
            },
        )
    return sections


def get_person(request, person_id, sort):
    """Return a TMDB person with credits enriched with the user's tracking data."""
    person = tmdb.person(person_id)

    person_credits = list(person["credits"])
    if sort == "date":
        person_credits.sort(key=lambda credit: credit["date"] or "0000", reverse=True)
    else:
        person_credits.sort(key=lambda credit: credit["votes"], reverse=True)

    groups = []
    for media_type in (MediaTypes.MOVIE.value, MediaTypes.TV.value):
        items = [
            credit for credit in person_credits if credit["media_type"] == media_type
        ]
        if not items:
            continue
        results = helpers.enrich_items_with_user_data(request, items, "person")
        tracked = [result for result in results if result["media"] is not None]
        groups.append(
            {
                "media_type": media_type,
                "results": results,
                "total": len(results),
                "tracked": len(tracked),
                "completed": sum(
                    1
                    for result in tracked
                    if result["media"].status == Status.COMPLETED.value
                ),
            },
        )

    return person, groups
