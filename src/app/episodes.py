"""Working with the episodes of a season: bulk edits, ratings and skips."""

import logging
from datetime import datetime, time

from django.utils import timezone

from app import helpers
from app.models import Episode, Item, MediaTypes, Season, Sources, Status
from app.providers import services

logger = logging.getLogger(__name__)

DATE_MODES = ("air", "now", "custom", "spread", "none")
BULK_ACTIONS = ("watch", "unwatch", "skip")


def get_or_create_season(user, media_id, source, season_number):
    """Return the user's season, starting to track it if needed."""
    try:
        return Season.objects.get(
            item__media_id=media_id,
            item__source=source,
            item__season_number=season_number,
            item__episode_number=None,
            user=user,
        )
    except Season.DoesNotExist:
        pass

    tv_with_seasons_metadata = services.get_media_metadata(
        "tv_with_seasons",
        media_id,
        source,
        [season_number],
    )
    season_metadata = tv_with_seasons_metadata[f"season/{season_number}"]

    item, _ = Item.objects.get_or_create(
        media_id=media_id,
        source=Sources.TMDB.value,
        media_type=MediaTypes.SEASON.value,
        season_number=season_number,
        defaults={
            "title": tv_with_seasons_metadata["title"],
            "image": season_metadata["image"],
        },
    )
    season = Season.objects.create(
        item=item,
        user=user,
        score=None,
        status=Status.IN_PROGRESS.value,
        notes="",
    )
    logger.info("%s did not exist, it was created successfully.", season)
    return season


def get_season_metadata(season):
    """Return the provider metadata of a tracked season."""
    return services.get_media_metadata(
        MediaTypes.SEASON.value,
        season.item.media_id,
        season.item.source,
        [season.item.season_number],
    )


def annotate(episodes):
    """Add the watch state of each episode to a processed episode list.

    ``watches`` are the real watches, ``skipped`` is True when the episode
    was only skipped, ``score`` is the user's rating and ``earlier_unwatched``
    counts the released episodes before it that have no entry yet.
    """
    earlier_unwatched = 0
    for episode in episodes:
        history = episode.get("history", [])
        episode["watches"] = [entry for entry in history if not entry.skipped]
        episode["skipped"] = bool(history) and not episode["watches"]
        episode["score"] = next(
            (entry.score for entry in history if entry.score is not None),
            None,
        )
        episode["earlier_unwatched"] = earlier_unwatched
        if not history and helpers.is_released_date(episode.get("air_date")):
            earlier_unwatched += 1
    return episodes


def to_datetime(value):
    """Return an aware datetime for a date, datetime or ISO string, else None."""
    if not value:
        return None
    if isinstance(value, str):
        try:
            value = datetime.fromisoformat(value)
        except ValueError:
            return None
    if not isinstance(value, datetime):
        value = datetime.combine(value, time.min)
    if timezone.is_naive(value):
        value = timezone.make_aware(value)
    return value


def spread_dates(start, end, count):
    """Return ``count`` datetimes evenly spread from ``start`` to ``end``."""
    if count <= 0:
        return []
    if count == 1 or end <= start:
        return [start] * count
    step = (end - start) / (count - 1)
    return [start + step * index for index in range(count)]


def resolve_dates(episodes_metadata, mode, custom=None, start=None, end=None):
    """Return the watch date of each episode for a bulk date mode."""
    now = timezone.now().replace(second=0, microsecond=0)
    if mode == "air":
        return [to_datetime(episode.get("air_date")) for episode in episodes_metadata]
    if mode == "custom":
        return [to_datetime(custom)] * len(episodes_metadata)
    if mode == "spread":
        first = to_datetime(start)
        last = to_datetime(end)
        if first and last:
            return spread_dates(first, last, len(episodes_metadata))
        return [first or last] * len(episodes_metadata)
    if mode == "none":
        return [None] * len(episodes_metadata)
    return [now] * len(episodes_metadata)


def watch_many(season, episode_numbers, dates):
    """Watch several episodes in order, skipping the ones already watched.

    Return the created Episode rows.
    """
    watched = set(
        Episode.objects.filter(related_season=season, skipped=False).values_list(
            "item__episode_number",
            flat=True,
        ),
    )
    created = []
    for episode_number, end_date in sorted(
        zip(episode_numbers, dates, strict=True),
        key=lambda pair: pair[0],
    ):
        if episode_number in watched:
            continue
        created.append(season.watch(episode_number, end_date))
    return created


def watch_previous(season, episode_number, season_metadata):
    """Watch every released episode before ``episode_number`` with no entry yet.

    Dates follow the user's quick watch date preference. Return the created
    Episode rows.
    """
    tracked = set(
        Episode.objects.filter(related_season=season).values_list(
            "item__episode_number",
            flat=True,
        ),
    )
    now = timezone.now().replace(second=0, microsecond=0)
    numbers = []
    dates = []
    for episode in season_metadata["episodes"]:
        number = episode["episode_number"]
        if number >= episode_number:
            break
        if number in tracked or not helpers.is_released_date(episode.get("air_date")):
            continue
        numbers.append(number)
        dates.append(
            to_datetime(season.user.resolve_watch_date(now, episode.get("air_date"))),
        )
    return watch_many(season, numbers, dates)


def skip_many(season, episode_numbers, *, review=""):
    """Mark episodes without any entry as skipped. Return the created rows."""
    created = []
    for episode_number in sorted(episode_numbers):
        episode = season.skip(episode_number, review=review)
        if episode is not None:
            created.append(episode)
    return created


def unwatch_many(season, episode_numbers):
    """Remove every entry of the given episodes. Return how many were removed."""
    entries = Episode.objects.filter(
        related_season=season,
        item__episode_number__in=episode_numbers,
    ).order_by("-item__episode_number")
    count = 0
    for episode in entries:
        # deleted one by one so the season and show statuses follow
        episode.delete()
        count += 1
    return count


def set_score(season, episode_number, score):
    """Rate an episode. Return False when the user has no entry for it."""
    entries = Episode.objects.filter(
        related_season=season,
        item__episode_number=episode_number,
    )
    if not entries.exists():
        return False
    # every rewatch of the episode shares the rating
    entries.update(score=score)
    return True
