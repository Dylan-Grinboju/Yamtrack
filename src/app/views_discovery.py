"""Views for finding something new: charts, people, ratings and random picks."""

import logging
import re
import secrets

from django.contrib import messages
from django.http import Http404
from django.shortcuts import redirect, render
from django.views.decorators.http import require_GET

from app import discovery, helpers, library
from app.models import MediaTypes, Sources
from app.providers import omdb
from app.templatetags import app_tags
from users.models import MediaStatusChoices

logger = logging.getLogger(__name__)

IMDB_ID_RE = re.compile(r"tt\d{5,12}")


def _get_page(request):
    """Return the requested page number, 1 when missing or invalid."""
    try:
        return max(int(request.GET.get("page", 1)), 1)
    except ValueError:
        return 1


@require_GET
def discover(request):
    """Browse trending, popular and upcoming media from the providers."""
    charts = discovery.get_charts(request.user)
    if not charts:
        return render(request, "app/discover.html", {"charts": {}})

    media_type = request.GET.get("type")
    if media_type not in charts:
        media_type = next(iter(charts))

    categories = charts[media_type]
    category = request.GET.get("category")
    if category not in categories:
        category = next(iter(categories))

    data = discovery.get_chart(media_type, category, _get_page(request))
    if data.get("results"):
        data = {
            **data,
            "results": helpers.enrich_items_with_user_data(
                request,
                data["results"],
                "discover",
            ),
        }

    context = {
        "charts": charts,
        "categories": categories,
        "category": category,
        "category_label": categories[category],
        "data": data,
        # the base template uses media_type to preselect the search type
        "media_type": media_type,
        "random_types": [
            media_type
            for media_type in request.user.get_enabled_media_types()
            if media_type != MediaTypes.SEASON.value
        ],
    }
    return render(request, "app/discover.html", context)


@require_GET
def person_details(request, source, person_id, name):  # noqa: ARG001 name for URL
    """Show a person with their credits and how much of them the user has seen."""
    if source != Sources.TMDB.value:
        raise Http404

    sort = request.GET.get("sort", "popular")
    person, groups = discovery.get_person(request, person_id, sort)

    context = {
        "person": person,
        "groups": groups,
        "sort": sort,
    }
    return render(request, "app/person.html", context)


@require_GET
def external_ratings(request, imdb_id):
    """Return the IMDb, Rotten Tomatoes and Metacritic tiles of a title."""
    if not IMDB_ID_RE.fullmatch(imdb_id):
        raise Http404
    return render(
        request,
        "app/components/external_ratings.html",
        {"ratings": omdb.ratings(imdb_id)},
    )


@require_GET
def random_pick(request, media_type):
    """Open a random entry of the user's list that matches the list filters.

    With no status selected it picks from Planning, the usual "what next?" pool.
    """
    filters = library.ListFilters.from_request(request)
    status = request.GET.get("status") or MediaStatusChoices.ALL
    if status == MediaStatusChoices.ALL:
        status = MediaStatusChoices.PLANNING

    media_ids = list(
        library.get_filtered_queryset(
            request.user,
            media_type,
            status,
            request.GET.get("search", ""),
            filters,
        ).values_list("id", flat=True),
    )
    if not media_ids:
        label = app_tags.media_type_readable_plural(media_type).lower()
        messages.info(
            request,
            f"No {label} with status {MediaStatusChoices(status).label} "
            "match these filters.",
        )
        return helpers.redirect_back(request)

    media = library.get_media(media_type, secrets.choice(media_ids))
    messages.success(request, f"Random pick: {media.item}")
    return redirect(app_tags.media_url(media.item))
