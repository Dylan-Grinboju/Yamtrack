"""Persist provider metadata on Items.

Provider responses are only cached for a day, so anything that has to be
filtered, sorted or aggregated across a whole library (genres, release year,
runtime, studios, people) is copied onto the ``Item`` row. The copy happens
inline wherever the metadata is already at hand and, for everything else
(imports, webhooks, rows that predate these fields), in a background task.
"""

import logging
import re
from datetime import date, timedelta

import requests
from django.conf import settings
from django.core.cache import cache
from django.utils import timezone

from app.models import Item, MediaTypes, Sources
from app.providers import services

logger = logging.getLogger(__name__)

ITEM_METADATA_FIELDS = (
    "genres",
    "release_date",
    "runtime_minutes",
    "country",
    "studios",
    "people",
)

# details keys holding the first release of an item, in order of preference
RELEASE_DATE_KEYS = (
    "release_date",
    "first_air_date",
    "start_date",
    "publish_date",
    "year",
)

# details keys holding the companies behind an item, by media type
STUDIO_KEYS = {
    MediaTypes.GAME.value: ("developers",),
    MediaTypes.BOOK.value: ("publisher", "publishers"),
    MediaTypes.COMIC.value: ("publisher",),
    MediaTypes.BOARDGAME.value: ("publishers",),
}
DEFAULT_STUDIO_KEYS = ("studios",)

# details keys holding people, mapped to the role stored with each person
PEOPLE_KEYS = {
    "author": "author",
    "authors": "author",
    "designers": "designer",
    "people": "creator",
}

MAX_CAST = 10
MAX_NAMES = 10
STALE_AFTER = timedelta(days=30)
BATCH_SIZE = 100
SYNC_LOCK_KEY = "item_metadata_sync_queued"
SYNC_LOCK_TIMEOUT = 60 * 10

YEAR_RE = re.compile(r"(\d{4})(?:-(\d{1,2}))?(?:-(\d{1,2}))?")
DURATION_RE = re.compile(r"(?:(\d+)\s*h)?\s*(?:(\d+)\s*m)?", re.IGNORECASE)


def parse_release_date(value):
    """Return a date from the loose date formats providers use.

    Accepts ``YYYY``, ``YYYY-MM`` and ``YYYY-MM-DD`` (missing parts default to
    the first month/day), plain integers and date objects. Anything else, such
    as "Spring 2001", falls back to the first four digit year found.
    """
    if not value:
        return None
    if isinstance(value, date):
        return value

    match = YEAR_RE.search(str(value))
    if not match:
        return None

    year, month, day = (int(part) if part else 1 for part in match.groups())
    try:
        return date(year, month, day)
    except ValueError:
        try:
            return date(year, 1, 1)
        except ValueError:
            return None


def parse_duration(value):
    """Return minutes from a readable duration such as "1h 30m" or "24 min"."""
    if not value:
        return None
    if isinstance(value, (int, float)):
        return int(value) or None

    match = DURATION_RE.search(str(value).strip())
    if not match or not any(match.groups()):
        return None
    hours, minutes = (int(part) if part else 0 for part in match.groups())
    return hours * 60 + minutes or None


def _names(value):
    """Return a list of plain names from a string, list of strings or dicts."""
    if not value:
        return []
    if isinstance(value, str):
        return [value]

    names = []
    for entry in value:
        name = entry.get("name") if isinstance(entry, dict) else entry
        if name and name not in names:
            names.append(str(name))
    return names[:MAX_NAMES]


def _detail_people(metadata, details):
    """Prefer identified Hardcover authors over duplicate name-only credits."""
    if metadata.get("source") == Sources.HARDCOVER:
        for author in (metadata.get("authors") or [])[:MAX_NAMES]:
            yield author["name"], "author", author["id"]

    for key, role in PEOPLE_KEYS.items():
        for name in _names(details.get(key)):
            yield name, role, None


def _people(metadata, details):
    """Return the people worth remembering for an item."""
    people = []
    seen = set()

    def add(name, role, person_id=None):
        if not name or (name, role) in seen:
            return
        seen.add((name, role))
        person = {"name": str(name), "role": role}
        if person_id is not None:
            person["id"] = person_id
        people.append(person)

    for member in (metadata.get("cast") or [])[:MAX_CAST]:
        add(member.get("name"), "actor", member.get("id"))

    for member in metadata.get("crew") or []:
        jobs = member.get("jobs") or []
        if "Director" in jobs:
            add(member.get("name"), "director", member.get("id"))
        elif "Creator" in jobs:
            add(member.get("name"), "creator", member.get("id"))

    for name, role, person_id in _detail_people(metadata, details):
        add(name, role, person_id)

    return people


def extract(media_type, metadata):
    """Return the Item field values found in a provider metadata dict."""
    details = metadata.get("details") or {}

    release_date = None
    for key in RELEASE_DATE_KEYS:
        release_date = parse_release_date(details.get(key))
        if release_date:
            break

    studios = []
    for key in STUDIO_KEYS.get(media_type, DEFAULT_STUDIO_KEYS):
        for name in _names(details.get(key)):
            if name not in studios:
                studios.append(name)

    runtime = metadata.get("runtime_minutes") or parse_duration(details.get("runtime"))

    return {
        "genres": _names(metadata.get("genres")),
        "release_date": release_date,
        "runtime_minutes": runtime,
        "country": str(details.get("country") or "")[:100],
        "studios": studios,
        "people": _people(metadata, details),
    }


def needs_sync(item):
    """Return True when an item's stored metadata is missing or stale."""
    if item.source == Sources.MANUAL.value:
        return False
    if item.metadata_synced_at is None:
        return True
    return timezone.now() - item.metadata_synced_at > STALE_AFTER


def apply(item, metadata, *, save=True):
    """Copy provider metadata onto an item and stamp it as synced."""
    values = extract(item.media_type, metadata)
    for field, value in values.items():
        setattr(item, field, value)
    item.metadata_synced_at = timezone.now()

    if save:
        item.save(update_fields=[*ITEM_METADATA_FIELDS, "metadata_synced_at"])
    return item


def apply_if_needed(item, metadata):
    """Apply metadata that is already at hand, unless the item is up to date."""
    if item is not None and needs_sync(item):
        apply(item, metadata)


def episode_fields(episode_metadata):
    """Return Item field values for one raw episode of a season response."""
    return {
        "release_date": parse_release_date(episode_metadata.get("air_date")),
        "runtime_minutes": episode_metadata.get("runtime") or None,
    }


def _mark_synced(item):
    """Stamp an item as synced without changing its metadata."""
    item.metadata_synced_at = timezone.now()
    item.save(update_fields=["metadata_synced_at"])


def _is_transient(error):
    """Return True for a provider error worth retrying: down or rate limited."""
    status = error.status_code
    return (
        status is None
        or status == requests.codes.too_many_requests
        or status >= requests.codes.internal_server_error
    )


def _sync_season(item):
    """Sync a season item together with all of its episode items."""
    tv_metadata = services.get_media_metadata(
        "tv_with_seasons",
        item.media_id,
        item.source,
        [item.season_number],
    )
    season_metadata = tv_metadata[f"season/{item.season_number}"]
    apply(item, season_metadata)

    episodes = {
        episode["episode_number"]: episode
        for episode in season_metadata.get("episodes", [])
    }
    episode_items = list(
        Item.objects.filter(
            media_id=item.media_id,
            source=item.source,
            media_type=MediaTypes.EPISODE.value,
            season_number=item.season_number,
        ),
    )
    now = timezone.now()
    for episode_item in episode_items:
        episode_metadata = episodes.get(episode_item.episode_number)
        if episode_metadata:
            for field, value in episode_fields(episode_metadata).items():
                setattr(episode_item, field, value)
        episode_item.genres = item.genres
        episode_item.metadata_synced_at = now

    Item.objects.bulk_update(
        episode_items,
        ["release_date", "runtime_minutes", "genres", "metadata_synced_at"],
        batch_size=200,
    )


def sync_item(item):
    """Fetch an item's metadata from its provider and store it.

    Return False when the provider could not be reached (rate limited, down),
    which leaves the item pending for a later run. Items the provider rejects
    or no longer knows are stamped as synced so they are not retried forever.
    """
    if item.source == Sources.MANUAL.value:
        _mark_synced(item)
        return True

    try:
        if item.media_type == MediaTypes.SEASON.value:
            _sync_season(item)
        elif item.media_type == MediaTypes.EPISODE.value:
            season_item = Item.objects.filter(
                media_id=item.media_id,
                source=item.source,
                media_type=MediaTypes.SEASON.value,
                season_number=item.season_number,
            ).first()
            if season_item:
                _sync_season(season_item)
            else:
                _mark_synced(item)
        else:
            metadata = services.get_media_metadata(
                item.media_type,
                item.media_id,
                item.source,
            )
            apply(item, metadata)
    except services.ProviderAPIError as error:
        logger.warning("Could not sync metadata for %s: %s", item, error)
        if _is_transient(error):
            return False
        _mark_synced(item)
    except (KeyError, TypeError, ValueError):
        logger.exception("Unexpected metadata for %s", item)
        _mark_synced(item)
    return True


def pending_items():
    """Return the items whose metadata was never fetched."""
    return Item.objects.filter(metadata_synced_at__isnull=True).exclude(
        source=Sources.MANUAL.value,
    )


def sync_pending(limit=BATCH_SIZE):
    """Sync up to ``limit`` unsynced items. Return how many are still pending.

    Seasons go last: syncing one also fills in its episodes, which removes
    most episode rows from the queue without a request of their own.
    """
    manual_items = Item.objects.filter(
        metadata_synced_at__isnull=True,
        source=Sources.MANUAL.value,
    )
    manual_items.update(metadata_synced_at=timezone.now())

    processed = 0
    # a provider that is down or rate limiting stops its own group only
    for media_types in (
        [
            media_type
            for media_type in MediaTypes.values
            if media_type not in (MediaTypes.SEASON.value, MediaTypes.EPISODE.value)
        ],
        [MediaTypes.SEASON.value],
        [MediaTypes.EPISODE.value],
    ):
        while processed < limit:
            item = pending_items().filter(media_type__in=media_types).first()
            if item is None:
                break
            if not sync_item(item):
                break
            processed += 1

    remaining = pending_items().count()
    logger.info(
        "Synced metadata for %s items, %s still pending",
        processed,
        remaining,
    )
    return remaining


def queue_sync():
    """Queue the background sync unless one was queued recently."""
    from app import tasks  # noqa: PLC0415

    if settings.TESTING:
        # tasks run inline under test, which would call the providers
        return
    if cache.add(SYNC_LOCK_KEY, 1, SYNC_LOCK_TIMEOUT):
        tasks.sync_item_metadata.delay()
