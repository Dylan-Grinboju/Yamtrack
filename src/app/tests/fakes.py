"""Provider stand-ins and builders shared by tests that must stay offline."""

from unittest.mock import patch

from app.models import TV, Item, MediaTypes, Movie, Season, Sources, Status

IMAGE = "http://example.com/image.jpg"


def season_metadata(episodes=5, runtime=30):
    """Return season metadata shaped like the TMDB provider's."""
    return {
        "media_id": "100",
        "source": Sources.TMDB.value,
        "media_type": MediaTypes.SEASON.value,
        "title": "Test Show",
        "season_title": "Season 1",
        "image": IMAGE,
        "synopsis": "A test season.",
        "score": 8.0,
        "score_count": 10,
        "season_number": 1,
        "max_progress": episodes,
        "runtime_minutes": runtime,
        "genres": ["Drama"],
        "details": {"first_air_date": "2020-01-01"},
        "episodes": [
            {
                "episode_number": number,
                "name": f"Episode {number}",
                "overview": f"What happens in episode {number}.",
                "air_date": f"2020-01-{number:02d}",
                "runtime": runtime,
                "still_path": None,
            }
            for number in range(1, episodes + 1)
        ],
    }


def patch_metadata(test_case, episodes=5, runtime=30):
    """Serve fake TV metadata for the length of a test. Return the mock."""

    def fake(media_type, _media_id, _source, _season_numbers=None, *_args, **_kwargs):
        season = season_metadata(episodes, runtime)
        if media_type == MediaTypes.SEASON.value:
            return season
        return {
            "media_id": "100",
            "source": Sources.TMDB.value,
            "media_type": MediaTypes.TV.value,
            "title": "Test Show",
            "image": IMAGE,
            "synopsis": "A test show.",
            "score": 8.0,
            "score_count": 10,
            "max_progress": episodes,
            "genres": ["Drama"],
            "details": {"first_air_date": "2020-01-01"},
            "related": {"seasons": [{"season_number": 1}]},
            "season/1": season,
        }

    patcher = patch("app.providers.services.get_media_metadata", side_effect=fake)
    mock = patcher.start()
    test_case.addCleanup(patcher.stop)
    return mock


def make_item(media_type=MediaTypes.MOVIE.value, media_id="1", **fields):
    """Create an Item with sensible defaults."""
    defaults = {
        "source": Sources.TMDB.value,
        "title": f"Title {media_id}",
        "image": IMAGE,
    }
    defaults.update(fields)
    return Item.objects.create(media_type=media_type, media_id=media_id, **defaults)


def make_movie(user, media_id="1", item_fields=None, **fields):
    """Create a tracked movie and its item."""
    item = make_item(MediaTypes.MOVIE.value, media_id, **(item_fields or {}))
    defaults = {"status": Status.COMPLETED.value}
    defaults.update(fields)
    return Movie.objects.create(item=item, user=user, **defaults)


def make_season(user, media_id="100", **item_fields):
    """Create a tracked show with its first season, without provider calls."""
    tv_item = make_item(MediaTypes.TV.value, media_id, title="Test Show")
    tv = TV(item=tv_item, user=user, status=Status.IN_PROGRESS.value)
    TV.save_base(tv)
    season_item = make_item(
        MediaTypes.SEASON.value,
        media_id,
        title="Test Show",
        season_number=1,
        **item_fields,
    )
    return Season.objects.create(
        item=season_item,
        user=user,
        related_tv=tv,
        status=Status.IN_PROGRESS.value,
    )
