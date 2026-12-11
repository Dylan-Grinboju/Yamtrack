"""Critic and audience ratings from the Open Movie Database (optional)."""

import logging

import requests
from django.conf import settings
from django.core.cache import cache

from app.providers import services

logger = logging.getLogger(__name__)
base_url = "https://www.omdbapi.com/"
SOURCE = "omdb"


def is_enabled():
    """Return whether an OMDb API key was configured."""
    return bool(settings.OMDB_API)


def ratings(imdb_id):
    """Return the IMDb, Rotten Tomatoes and Metacritic ratings of a title.

    Return None when OMDb is not configured or does not know the title.
    """
    if not is_enabled() or not imdb_id:
        return None

    cache_key = f"{SOURCE}_ratings_{imdb_id}"
    data = cache.get(cache_key)
    if data is not None:
        return data or None

    try:
        response = services.api_request(
            SOURCE,
            "GET",
            base_url,
            params={"apikey": settings.OMDB_API, "i": imdb_id},
        )
    except requests.exceptions.RequestException as error:
        logger.warning("Could not fetch OMDb ratings for %s: %s", imdb_id, error)
        return None

    data = {}
    if response.get("Response") == "True":
        if response.get("imdbRating") not in (None, "N/A"):
            data["imdb"] = {
                "score": response["imdbRating"],
                "votes": response.get("imdbVotes", ""),
                "url": f"https://www.imdb.com/title/{imdb_id}/",
            }
        for rating in response.get("Ratings", []):
            if rating.get("Source") == "Rotten Tomatoes":
                data["rotten_tomatoes"] = rating.get("Value")
            elif rating.get("Source") == "Metacritic":
                data["metacritic"] = rating.get("Value", "").split("/")[0]

    # an empty dict is cached too, so unknown titles are not requested again
    cache.set(cache_key, data)
    return data or None
