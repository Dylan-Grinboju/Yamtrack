import logging
from enum import IntEnum

import requests
from django.conf import settings
from django.core.cache import cache
from django.urls import reverse
from django.utils import timezone

from app import helpers
from app.models import MediaTypes, Sources
from app.providers import services

logger = logging.getLogger(__name__)
base_url = "https://api.igdb.com/v4"

MAX_SCREENSHOTS = 12
MAX_VIDEOS = 8

DISCOVER_TIMEOUT = 60 * 60 * 6  # 6 hours
DISCOVER_CATEGORIES = {
    "popular": "Popular",
    "recent": "New releases",
    "upcoming": "Upcoming",
    "top_rated": "Top rated",
}


class ExternalGameSource(IntEnum):
    """External game source IDs from IGDB API."""

    STEAM = 1
    GOG = 5
    YOUTUBE = 10
    MICROSOFT = 11
    APPLE = 13
    TWITCH = 14
    ANDROID = 15
    AMAZON_ASIN = 20
    AMAZON_LUNA = 22
    AMAZON_ADG = 23
    EPIC_GAME_STORE = 26
    OCULUS = 28
    UTOMIK = 29
    ITCH_IO = 30
    XBOX_MARKETPLACE = 31
    KARTRIDGE = 32
    PLAYSTATION_STORE_US = 36
    FOCUS_ENTERTAINMENT = 37
    XBOX_GAME_PASS_ULTIMATE_CLOUD = 54
    GAMEJOLT = 55


def handle_error(error):
    """Handle IGDB API errors."""
    error_resp = error.response
    status_code = error_resp.status_code

    # Invalid access token, expired or revoked
    if status_code == requests.codes.unauthorized:
        logger.warning(
            "%s: Invalid access token, refreshing",
            Sources.IGDB.label,
        )
        cache.delete(f"{Sources.IGDB.value}_access_token")
        return {"retry": True}

    try:
        error_json = error_resp.json()
    except requests.exceptions.JSONDecodeError as json_error:
        logger.exception("Failed to decode JSON response")
        raise services.ProviderAPIError(Sources.IGDB.value, error) from json_error

    # Invalid keys
    if status_code in (requests.codes.bad_request, requests.codes.forbidden):
        try:
            details = error_json.get("message").capitalize()
            if details:
                raise services.ProviderAPIError(
                    Sources.IGDB.value,
                    error,
                    details,
                )
        # it can be other error format
        except (KeyError, AttributeError):
            logger.exception("Unexpected error format from IGDB API")
            raise services.ProviderAPIError(Sources.IGDB.value, error) from None

    raise services.ProviderAPIError(Sources.IGDB.value, error)


def get_access_token():
    """Return the access token for the IGDB API."""
    access_token = cache.get(f"{Sources.IGDB.value}_access_token")
    if access_token is None:
        url = "https://id.twitch.tv/oauth2/token"
        json = {
            "client_id": settings.IGDB_ID,
            "client_secret": settings.IGDB_SECRET,
            "grant_type": "client_credentials",
        }

        try:
            response = services.api_request(
                Sources.IGDB.value,
                "POST",
                url,
                params=json,
            )
        except requests.exceptions.HTTPError as error:
            handle_error(error)

        access_token = response["access_token"]
        cache.set(
            f"{Sources.IGDB.value}_access_token",
            access_token,
            response["expires_in"] - 60,
        )  # 1 min buffer to avoid using an expired token
    return access_token


def external_game(external_id, source=ExternalGameSource.STEAM):
    """Find IGDB game by external ID using the external_game endpoint.

    Args:
        external_id (str): The external ID (e.g., Steam App ID)
        source (ExternalGameSource): The external game source (defaults to Steam)

    Returns:
        int or None: IGDB game ID if found, None otherwise
    """
    cache_key = f"external_game_{Sources.IGDB.value}_{source}_{external_id}"
    data = cache.get(cache_key)

    if data is None:
        access_token = get_access_token()
        url = f"{base_url}/external_games"
        query = (
            f'fields game; where uid = "{external_id}" & '
            f"external_game_source = {source};"
        )
        headers = {
            "Client-ID": settings.IGDB_ID,
            "Authorization": f"Bearer {access_token}",
        }

        try:
            response = services.api_request(
                Sources.IGDB.value,
                "POST",
                url,
                data=query,
                headers=headers,
            )
        except requests.exceptions.HTTPError as error:
            error_resp = handle_error(error)
            if error_resp and error_resp.get("retry"):
                # Retry the request with the new access token
                headers["Authorization"] = f"Bearer {get_access_token()}"
                response = services.api_request(
                    Sources.IGDB.value,
                    "POST",
                    url,
                    data=query,
                    headers=headers,
                )

        # Return the IGDB game ID if found, None otherwise
        if response and len(response) > 0:
            data = response[0].get("game")
            logger.debug(
                "Found IGDB match for external ID %s (source: %s): %s",
                external_id,
                source.name,
                data,
            )
        else:
            data = None
            logger.debug(
                "No IGDB match found for external ID %s (source: %s)",
                external_id,
                source.name,
            )

        cache.set(cache_key, data)

    return data


def search(query, page):
    """Search for games on IGDB using MultiQuery."""
    cache_key = f"search_v2_{Sources.IGDB.value}_{MediaTypes.GAME.value}_{query}_{page}"
    data = cache.get(cache_key)

    if data is None:
        access_token = get_access_token()
        url = f"{base_url}/multiquery"
        headers = {
            "Client-ID": settings.IGDB_ID,
            "Authorization": f"Bearer {access_token}",
        }

        base_conditions = (
            f'where name ~ *"{query}"* & game_type = (0,1,2,3,4,5,6,7,8,9,10)'
        )

        if not settings.IGDB_NSFW:
            base_conditions += " & themes != (42)"

        offset = (page - 1) * settings.PER_PAGE

        # Create the multiquery with both search and count
        multiquery = (
            'query games "SearchResults" {'
            "fields name,cover.image_id,first_release_date;"
            "sort total_rating_count desc;"
            f"limit {settings.PER_PAGE};"
            f"offset {offset};"
            f"{base_conditions};"
            "};"
            'query games/count "TotalCount" {'
            f"{base_conditions};"
            "};"
        )

        try:
            response = services.api_request(
                Sources.IGDB.value,
                "POST",
                url,
                data=multiquery,
                headers=headers,
            )

        except requests.exceptions.HTTPError as error:
            error_resp = handle_error(error)
            if error_resp and error_resp.get("retry"):
                # Retry the request with the new access token
                headers["Authorization"] = f"Bearer {get_access_token()}"
                response = services.api_request(
                    Sources.IGDB.value,
                    "POST",
                    url,
                    data=multiquery,
                    headers=headers,
                )

        search_results = next(
            (item["result"] for item in response if item["name"] == "SearchResults"),
            [],
        )
        total_results = next(
            (item["count"] for item in response if item["name"] == "TotalCount"),
            0,
        )

        results = [
            {
                "media_id": media["id"],
                "source": Sources.IGDB.value,
                "media_type": MediaTypes.GAME.value,
                "title": media["name"],
                "year": (get_start_date(media) or "")[:4],
                "image": get_image_url(media),
            }
            for media in search_results
        ]

        data = helpers.format_search_response(
            page,
            settings.PER_PAGE,
            total_results,
            results,
        )

        cache.set(cache_key, data)

    return data


def game(media_id):
    """Return the metadata for the selected game from IGDB."""
    cache_key = f"{Sources.IGDB.value}_{MediaTypes.GAME.value}_{media_id}"
    data = cache.get(cache_key)
    if data is None:
        access_token = get_access_token()
        url = f"{base_url}/multiquery"
        multiquery = (
            'query games "GameData" {'
            "fields name,cover.image_id,artworks.image_id,"
            "screenshots.image_id,videos.video_id,videos.name,"
            "url,summary,game_type,first_release_date,total_rating,total_rating_count,"
            "genres.name,themes.name,platforms.name,involved_companies.company.name,"
            "involved_companies.developer,involved_companies.publisher,"
            "collections.name,collections.games.name,"
            "collections.games.cover.image_id,collections.games.game_type,"
            "collections.games.first_release_date,franchises.name,"
            "parent_game.name,parent_game.cover.image_id,"
            "remasters.name,remasters.cover.image_id,"
            "remakes.name,remakes.cover.image_id,"
            "expansions.name,expansions.cover.image_id,"
            "standalone_expansions.name,standalone_expansions.cover.image_id,"
            "expanded_games.name,expanded_games.cover.image_id,"
            "similar_games.name,similar_games.cover.image_id,"
            "dlcs.name,dlcs.cover.image_id;"
            f"where id = {media_id};"
            "};"
            'query games "ChildGames" {'
            "fields name,cover.image_id,game_type,first_release_date;"
            f"where parent_game = {media_id};"
            "sort first_release_date asc;"
            "limit 500;"
            "};"
            'query game_time_to_beats "TTBData" {'
            "fields hastily,normally,completely;"
            f"where game_id = {media_id};"
            "};"
        )
        headers = {
            "Client-ID": settings.IGDB_ID,
            "Authorization": f"Bearer {access_token}",
        }

        try:
            response = services.api_request(
                Sources.IGDB.value,
                "POST",
                url,
                data=multiquery,
                headers=headers,
            )
        except requests.exceptions.HTTPError as error:
            error_resp = handle_error(error)
            if error_resp and error_resp.get("retry"):
                # Retry the request with the new access token
                headers["Authorization"] = f"Bearer {get_access_token()}"
                response = services.api_request(
                    Sources.IGDB.value,
                    "POST",
                    url,
                    data=multiquery,
                    headers=headers,
                )

        results = {item["name"]: item.get("result", []) for item in response}

        # Check if response is empty (no results found)
        game_results = results.get("GameData", [])
        if not game_results:
            services.raise_not_found_error(
                Sources.IGDB.value,
                media_id,
                "game",
            )
        game_response = game_results[0]  # response is a list with a single element

        ttb_results = results.get("TTBData", [])
        time_to_beat = None
        if ttb_results:
            entry = ttb_results[0]  # response is a list with a single element
            ttb_data = {k: v for k, v in entry.items() if k != "id" and v is not None}
            time_to_beat = ttb_data or None

        data = {
            "media_id": game_response["id"],
            "source": Sources.IGDB.value,
            "source_url": game_response["url"],
            "media_type": MediaTypes.GAME.value,
            "title": game_response["name"],
            "max_progress": None,
            "image": get_image_url(game_response),
            "synopsis": game_response.get("summary", "No synopsis available."),
            "genres": get_list(game_response, "genres"),
            "score": get_score(game_response),
            "score_count": game_response.get("total_rating_count"),
            "details": {
                "format": get_game_type(game_response["game_type"]),
                "release_date": get_start_date(game_response),
                "themes": get_list(game_response, "themes"),
                "platforms": get_list(game_response, "platforms"),
                "developers": get_company_links(game_response, "developer"),
                "publishers": get_company_links(game_response, "publisher"),
                "series": get_group_links(game_response, "collections"),
                "franchise": get_group_links(game_response, "franchises"),
            },
            "related": get_game_related(
                game_response,
                results.get("ChildGames", []),
            ),
            "related_links": get_related_links(game_response),
            "time_to_beat": time_to_beat,
            "screenshots": get_screenshots(game_response),
            "videos": get_videos(game_response),
        }
        cache.set(cache_key, data)
    return data


def get_image_url(response):
    """Return the image URL for the media."""
    # when no image, cover is not present in the response
    # e.g game: 287348
    try:
        return f"https://images.igdb.com/igdb/image/upload/t_original/{response['cover']['image_id']}.jpg"
    except KeyError:
        return settings.IMG_NONE


def get_screenshots(response):
    """Return the screenshots of a game as thumbnail and full size URLs."""
    base = "https://images.igdb.com/igdb/image/upload"
    return [
        {
            "thumbnail": f"{base}/t_screenshot_med/{screenshot['image_id']}.jpg",
            "image": f"{base}/t_1080p/{screenshot['image_id']}.jpg",
        }
        for screenshot in response.get("screenshots", [])[:MAX_SCREENSHOTS]
        if screenshot.get("image_id")
    ]


def get_videos(response):
    """Return the YouTube videos of a game, trailers first."""
    videos = [
        {
            "key": video["video_id"],
            "name": video.get("name") or "Video",
            "type": video.get("name") or "Video",
            "image": f"https://i.ytimg.com/vi/{video['video_id']}/hqdefault.jpg",
        }
        for video in response.get("videos", [])
        if video.get("video_id")
    ]
    videos.sort(key=lambda video: "trailer" not in video["name"].lower())
    return videos[:MAX_VIDEOS]


def get_game_type(game_type_id):
    """Return the game_type of the game."""
    game_type_mapping = {
        0: "Main game",
        1: "DLC",
        2: "Expansion",
        3: "Bundle",
        4: "Standalone expansion",
        5: "Mod",
        6: "Episode",
        7: "Season",
        8: "Remake",
        9: "Remaster",
        10: "Expanded game",
        11: "Port",
        12: "Fork",
        13: "Pack",
        14: "Update",
    }
    return game_type_mapping.get(game_type_id)


def get_start_date(response):
    """Return the start date of the game."""
    # when no release date, first_release_date is not present in the response
    # e.g game: 210710
    try:
        return timezone.datetime.fromtimestamp(
            response["first_release_date"],
            tz=timezone.get_current_timezone(),
        ).strftime("%Y-%m-%d")
    except KeyError:
        return None


def get_list(response, field):
    """Return the list of names from a list of dictionaries."""
    # when no data of field, field is not present in the response
    # e.g game: 25222
    try:
        return [item["name"] for item in response[field]]
    except KeyError:
        return None


def get_companies(response):
    """Return the companies involved in the game."""
    # when no companies, involved_companies is not present in the response
    # e.g game: 238417
    try:
        return [
            company["company"]["name"] for company in response["involved_companies"]
        ]
    except KeyError:
        return None


def get_company_links(response, role):
    """Return the companies with the given role, linked to their game pages."""
    companies = []
    seen = set()
    for involved in response.get("involved_companies", []):
        company = involved.get("company")
        if not involved.get(role) or not company or company["id"] in seen:
            continue
        seen.add(company["id"])
        companies.append(
            {
                "name": company["name"],
                "url": reverse(
                    "game_browse",
                    kwargs={"kind": "company", "browse_id": company["id"]},
                )
                + ("?role=published" if role == "publisher" else ""),
            },
        )
    return companies or None


def get_group_links(response, field):
    """Return series (collections) or franchises linked to their game pages."""
    kind = BROWSE_FIELD_KINDS[field]
    groups = [
        {
            "name": group["name"],
            "url": reverse(
                "game_browse",
                kwargs={"kind": kind, "browse_id": group["id"]},
            ),
        }
        for group in response.get(field, [])
        if group.get("name")
    ]
    return groups or None


# IGDB game_type -> related section on the details page
CHILD_GAME_SECTIONS = {
    1: "dlcs",
    2: "expansions",
    4: "standalone_expansions",
    6: "episodes_and_seasons",
    7: "episodes_and_seasons",
    3: "bundles_and_packs",
    13: "bundles_and_packs",
    8: "remakes",
    9: "remasters",
    10: "expanded_games",
    11: "ports",
}

# game types shown when listing a series, franchise or company's games
MAIN_GAME_TYPES = (0, 2, 4, 8, 9, 10)

BROWSE_FIELD_KINDS = {"collections": "series", "franchises": "franchise"}


def get_game_related(game_response, child_games):
    """Return the related sections for a game.

    IGDB's per-game ``dlcs``/``expansions`` arrays are often incomplete, so
    they are merged with every game whose ``parent_game`` is this game.
    """
    sections = {
        "parent_game": [],
        "dlcs": [],
        "expansions": [],
        "standalone_expansions": [],
        "episodes_and_seasons": [],
        "bundles_and_packs": [],
        "series": [],
        "remasters": [],
        "remakes": [],
        "expanded_games": [],
        "ports": [],
        "recommendations": [],
    }
    seen = {section: set() for section in sections}

    def add(section, games):
        for related_game in games or []:
            if related_game["id"] in seen[section]:
                continue
            seen[section].add(related_game["id"])
            sections[section].append(related_game)

    for child in child_games:
        section = CHILD_GAME_SECTIONS.get(child.get("game_type"))
        if section:
            add(section, [child])

    add("dlcs", game_response.get("dlcs"))
    add("expansions", game_response.get("expansions"))
    add("standalone_expansions", game_response.get("standalone_expansions"))
    add("remasters", game_response.get("remasters"))
    add("remakes", game_response.get("remakes"))
    add("expanded_games", game_response.get("expanded_games"))

    series_games = [
        series_game
        for collection in game_response.get("collections", [])
        for series_game in collection.get("games", [])
        if isinstance(series_game, dict)
        and series_game.get("game_type") in MAIN_GAME_TYPES
        and series_game["id"] != game_response["id"]
    ]
    series_games.sort(
        key=lambda series_game: series_game.get("first_release_date", float("inf")),
    )
    add("series", series_games)

    add("recommendations", game_response.get("similar_games"))

    related = {"parent_game": get_parent(game_response.get("parent_game"))}
    related.update(
        {
            section: get_related(games)
            for section, games in sections.items()
            if section != "parent_game"
        },
    )
    return related


def get_related_links(game_response):
    """Return 'view all' links for related sections."""
    links = {}
    collections = game_response.get("collections", [])
    if collections:
        links["series"] = reverse(
            "game_browse",
            kwargs={"kind": "series", "browse_id": collections[0]["id"]},
        )
    return links


def _post(endpoint, body):
    """POST an APIcalypse query to IGDB, refreshing the token once if needed."""
    url = f"{base_url}/{endpoint}"
    headers = {
        "Client-ID": settings.IGDB_ID,
        "Authorization": f"Bearer {get_access_token()}",
    }
    try:
        return services.api_request(
            Sources.IGDB.value,
            "POST",
            url,
            data=body,
            headers=headers,
        )
    except requests.exceptions.HTTPError as error:
        error_resp = handle_error(error)
        if error_resp and error_resp.get("retry"):
            headers["Authorization"] = f"Bearer {get_access_token()}"
            return services.api_request(
                Sources.IGDB.value,
                "POST",
                url,
                data=body,
                headers=headers,
            )
        raise


BROWSE_ROLES = ("developed", "published")


def browse(kind, browse_id, page, role="developed"):
    """Return the games of a company, series (collection) or franchise."""
    if role not in BROWSE_ROLES:
        role = "developed"
    cache_key = f"browse_{Sources.IGDB.value}_{kind}_{browse_id}_{role}_{page}"
    data = cache.get(cache_key)
    if data is not None:
        return data

    browse_id = int(browse_id)
    role_counts = None
    image = None
    description = None

    if kind == "company":
        companies = _post(
            "companies",
            "fields name,description,url,logo.image_id,developed,published;"
            f"where id = {browse_id};",
        )
        if not companies:
            services.raise_not_found_error(Sources.IGDB.value, browse_id, "company")
        group = companies[0]
        game_ids = group.get(role, [])
        role_counts = {
            browse_role: len(group.get(browse_role, [])) for browse_role in BROWSE_ROLES
        }
        description = group.get("description")
        if group.get("logo"):
            image = (
                "https://images.igdb.com/igdb/image/upload/t_logo_med/"
                f"{group['logo']['image_id']}.png"
            )
        condition = f"id = ({','.join(map(str, game_ids))})" if game_ids else None
        sort = "first_release_date desc"
    elif kind in ("series", "franchise"):
        endpoint = "collections" if kind == "series" else "franchises"
        groups = _post(endpoint, f"fields name,url; where id = {browse_id};")
        if not groups:
            services.raise_not_found_error(Sources.IGDB.value, browse_id, kind)
        group = groups[0]
        condition = f"{endpoint} = ({browse_id})"
        sort = "first_release_date asc"
    else:
        services.raise_not_found_error(Sources.IGDB.value, browse_id, kind)

    search_results = []
    total_results = 0
    if condition:
        condition += f" & game_type = ({','.join(map(str, MAIN_GAME_TYPES))})"
        if not settings.IGDB_NSFW:
            condition += " & themes != (42)"
        offset = (page - 1) * settings.PER_PAGE
        response = _post(
            "multiquery",
            'query games "Results" {'
            "fields name,cover.image_id,first_release_date;"
            f"sort {sort};"
            f"limit {settings.PER_PAGE};"
            f"offset {offset};"
            f"where {condition};"
            "};"
            'query games/count "Total" {'
            f"where {condition};"
            "};",
        )
        search_results = next(
            (item["result"] for item in response if item["name"] == "Results"),
            [],
        )
        total_results = next(
            (item["count"] for item in response if item["name"] == "Total"),
            0,
        )

    results = [
        {
            "media_id": game_result["id"],
            "source": Sources.IGDB.value,
            "media_type": MediaTypes.GAME.value,
            "title": game_result["name"],
            "image": get_image_url(game_result),
        }
        for game_result in search_results
    ]

    data = helpers.format_search_response(
        page,
        settings.PER_PAGE,
        total_results,
        results,
    )
    data.update(
        {
            "kind": kind,
            "browse_id": browse_id,
            "name": group["name"],
            "source_url": group.get("url"),
            "description": description,
            "image": image,
            "role": role if kind == "company" else None,
            "role_counts": role_counts,
        },
    )
    cache.set(cache_key, data)
    return data


def get_score(response):
    """Return the score of the game."""
    # when no score, total_rating is not present in the response
    try:
        score = response["total_rating"]  # returns e.g 92.70730625238252
        return round(score / 10, 1)
    except KeyError:
        return None


def get_parent(parent_game):
    """Return the parent game to the selected game."""
    if parent_game:
        return [
            {
                "source": Sources.IGDB.value,
                "media_id": parent_game["id"],
                "media_type": MediaTypes.GAME.value,
                "title": parent_game["name"],
                "image": get_image_url(parent_game),
            },
        ]
    return []


def get_related(related_medias):
    """Return the related games to the selected game."""
    if related_medias:
        return [
            {
                "source": Sources.IGDB.value,
                "media_id": game["id"],
                "media_type": MediaTypes.GAME.value,
                "title": game["name"],
                "image": get_image_url(game),
            }
            for game in related_medias
        ]
    return []


def discover(category, page=1):
    """Return a page of an IGDB chart: popular, new, upcoming or top rated."""
    cache_key = f"discover_{Sources.IGDB.value}_{category}_{page}"
    data = cache.get(cache_key)
    if data is not None:
        return data

    now = int(timezone.now().timestamp())
    year = 60 * 60 * 24 * 365
    month = 60 * 60 * 24 * 30
    queries = {
        # the most rated games released in the last two years
        "popular": (
            (
                f"first_release_date > {now - 2 * year} "
                f"& first_release_date <= {now} & total_rating_count > 0"
            ),
            "total_rating_count desc",
        ),
        "recent": (
            (
                f"first_release_date > {now - 3 * month} "
                f"& first_release_date <= {now} & cover != null"
            ),
            "first_release_date desc",
        ),
        "upcoming": (
            f"first_release_date > {now} & hypes > 0",
            "hypes desc",
        ),
        "top_rated": (
            "total_rating_count > 300",
            "total_rating desc",
        ),
    }
    condition, sort = queries[category]
    condition += f" & game_type = ({','.join(map(str, MAIN_GAME_TYPES))})"
    if not settings.IGDB_NSFW:
        condition += " & themes != (42)"

    offset = (page - 1) * settings.PER_PAGE
    response = _post(
        "multiquery",
        'query games "Results" {'
        "fields name,cover.image_id,first_release_date;"
        f"sort {sort};"
        f"limit {settings.PER_PAGE};"
        f"offset {offset};"
        f"where {condition};"
        "};"
        'query games/count "Total" {'
        f"where {condition};"
        "};",
    )
    search_results = next(
        (item["result"] for item in response if item["name"] == "Results"),
        [],
    )
    total_results = next(
        (item["count"] for item in response if item["name"] == "Total"),
        0,
    )
    results = [
        {
            "media_id": game_result["id"],
            "source": Sources.IGDB.value,
            "media_type": MediaTypes.GAME.value,
            "title": game_result["name"],
            "image": get_image_url(game_result),
        }
        for game_result in search_results
    ]
    # keep the charts browsable but bounded
    total_results = min(total_results, settings.PER_PAGE * 10)
    data = helpers.format_search_response(
        page,
        settings.PER_PAGE,
        total_results,
        results,
    )
    cache.set(cache_key, data, DISCOVER_TIMEOUT)
    return data
