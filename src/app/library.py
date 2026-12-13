"""Filtering, sorting and bulk editing of a user's media lists."""

import json
import logging
from dataclasses import dataclass
from urllib.parse import urlencode

from django.apps import apps
from django.core.paginator import Paginator
from django.db.models import Q, QuerySet
from django.db.models.functions import Lower

from app import metadata
from app.models import BasicMedia, Item, MediaTypes, Status
from users.models import MediaSortChoices, MediaStatusChoices

logger = logging.getLogger(__name__)

DECADE_SUFFIX = "s"
DECADE_LENGTH = 10
FILTER_PARAMS = ("genre", "year", "unrated")
# query params that make up a saved view
VIEW_PARAMS = ("status", "sort", "search", *FILTER_PARAMS)

# sorts computed in Python because they depend on provider data per entry
TIME_LEFT_SORT = MediaSortChoices.TIME_LEFT.value

BULK_ACTIONS = ("status", "score", "delete")

ITEMS_PER_PAGE = 32
MAX_SCORE = 10


@dataclass
class ListFilters:
    """The metadata filters of a media list."""

    genre: str = ""
    year: str = ""
    unrated: bool = False
    item_ids: QuerySet | None = None
    only_entries: set | None = None
    exclude_entries: set | None = None

    @classmethod
    def from_params(cls, params):
        """Build the filters from a dict of query params."""
        return cls(
            genre=(params.get("genre") or "").strip(),
            year=(params.get("year") or "").strip(),
            unrated=str(params.get("unrated") or "").lower() in ("1", "true", "on"),
        )

    @classmethod
    def from_request(cls, request):
        """Build the filters from the query string of a request."""
        return cls.from_params(request.GET)

    def as_params(self):
        """Return the active filters as query params."""
        params = {}
        if self.genre:
            params["genre"] = self.genre
        if self.year:
            params["year"] = self.year
        if self.unrated:
            params["unrated"] = "1"
        return params

    def as_query(self):
        """Return the active filters as a query string, "?" included."""
        params = self.as_params()
        return f"?{urlencode(params)}" if params else ""

    def year_range(self):
        """Return the (first, last) release year selected, or None.

        ``year`` is either a single year ("1999") or a decade ("1990s").
        """
        value = self.year
        is_decade = value.endswith(DECADE_SUFFIX)
        digits = value[: -len(DECADE_SUFFIX)] if is_decade else value
        if not digits.isdigit():
            return None
        start = int(digits)
        return (start, start + DECADE_LENGTH - 1) if is_decade else (start, start)

    def apply(self, queryset, user):
        """Filter the media queryset of a user."""
        if self.item_ids is not None:
            queryset = queryset.filter(item_id__in=self.item_ids)
        if self.only_entries is not None:
            queryset = queryset.filter(pk__in=self.only_entries)
        if self.exclude_entries:
            queryset = queryset.exclude(pk__in=self.exclude_entries)
        if self.genre:
            # genres is a JSON list of names: match the quoted name so that
            # "Adventure" does not also find "Action & Adventure". Databases
            # differ in whether they keep non-ASCII characters escaped.
            queryset = queryset.filter(
                Q(item__genres__icontains=json.dumps(self.genre))
                | Q(item__genres__icontains=json.dumps(self.genre, ensure_ascii=False)),
            )
        year_range = self.year_range()
        if year_range:
            queryset = queryset.filter(
                item__release_date__year__gte=year_range[0],
                item__release_date__year__lte=year_range[1],
            )
        if self.unrated:
            # unrated means no entry of the item has a score, repeats included
            rated_items = queryset.model.objects.filter(
                user=user,
                score__isnull=False,
            ).values("item_id")
            queryset = queryset.exclude(item_id__in=rated_items)
        return queryset


def get_media(media_type, instance_id):
    """Return a media instance by id."""
    model = apps.get_model(app_label="app", model_name=media_type)
    return model.objects.select_related("item").get(id=instance_id)


def get_filtered_queryset(user, media_type, status, search, filters):
    """Return the latest entry per item of a user's list, unsorted."""
    queryset = BasicMedia.objects.get_media_list(
        user=user,
        media_type=media_type,
        status_filter=status or MediaStatusChoices.ALL,
        sort_filter=None,
        search=search,
    )
    return filters.apply(queryset, user)


def get_media_list(user, media_type, status, sort, search, filters):
    """Return a user's list, filtered and sorted.

    A queryset, except for sorts that are computed per entry, which return a
    list with ``max_progress`` and ``time_left`` already annotated.
    """
    if sort == TIME_LEFT_SORT:
        queryset = get_filtered_queryset(user, media_type, status, search, filters)
        media_list = list(queryset.order_by(Lower("item__title")))
        BasicMedia.objects.annotate_max_progress(media_list, media_type)
        for media in media_list:
            annotate_time_left(media, media_type)
        media_list.sort(key=_time_left_key)
        return media_list

    queryset = BasicMedia.objects.get_media_list(
        user=user,
        media_type=media_type,
        status_filter=status or MediaStatusChoices.ALL,
        sort_filter=sort,
        search=search,
    )
    return filters.apply(queryset, user)


def get_media_page(user, media_type, status, sort, search, filters, *, page):
    """Return one page of a user's list, with progress and time left set."""
    media_list = get_media_list(user, media_type, status, sort, search, filters)
    media_page = Paginator(media_list, ITEMS_PER_PAGE).get_page(page)

    if sort != TIME_LEFT_SORT:
        # the time left sort annotates the whole list to be able to order it
        BasicMedia.objects.annotate_max_progress(media_page.object_list, media_type)
        for media in media_page.object_list:
            annotate_time_left(media, media_type)
    return media_page


def get_list_tools(viewer, owner, media_type, filters):
    """Return the template context of the list toolbar: filters and views."""
    is_own_list = viewer == owner
    pending_metadata = is_own_list and metadata.pending_items().exists()
    if pending_metadata:
        metadata.queue_sync()

    return {
        "filters": filters,
        "facets": get_facets(owner, media_type),
        "saved_views": (
            viewer.saved_views.filter(media_type=media_type) if is_own_list else []
        ),
        "bulk_statuses": Status.choices,
        "pending_metadata": pending_metadata,
    }


def annotate_time_left(media, media_type):
    """Set ``time_left`` on a media that already has ``max_progress``.

    ``time_left`` is a dict with the remaining ``count`` and ``minutes``
    (either can be None), or None when the entry is finished or unknown.
    """
    media.time_left = None
    if media.status in (Status.COMPLETED.value, Status.DROPPED.value):
        return

    runtime = media.item.runtime_minutes
    if media_type == MediaTypes.MOVIE.value:
        if runtime:
            media.time_left = {"count": None, "minutes": runtime}
        return

    max_progress = getattr(media, "max_progress", None)
    if not max_progress or media_type == MediaTypes.GAME.value:
        return

    remaining = max_progress - media.progress
    if remaining <= 0:
        return

    has_runtime = media_type in (
        MediaTypes.TV.value,
        MediaTypes.SEASON.value,
        MediaTypes.ANIME.value,
    )
    media.time_left = {
        "count": remaining,
        "minutes": remaining * runtime if runtime and has_runtime else None,
    }


def _time_left_key(media):
    """Sort the quickest to finish first, unknown and finished entries last."""
    time_left = media.time_left
    if time_left is None:
        return (2, 0)
    if time_left["minutes"] is not None:
        return (0, time_left["minutes"])
    return (1, time_left["count"])


def get_facets(user, media_type):
    """Return the genres and release decades found in a user's list."""
    model = apps.get_model(app_label="app", model_name=media_type)
    rows = (
        Item.objects.filter(
            id__in=model.objects.filter(user=user).values("item_id"),
        )
        .values_list("genres", "release_date")
        .distinct()
    )

    genres = set()
    decades = set()
    for item_genres, release_date in rows:
        genres.update(item_genres or [])
        if release_date:
            decades.add(release_date.year // DECADE_LENGTH * DECADE_LENGTH)

    return {
        "genres": sorted(genres, key=str.lower),
        "decades": [
            f"{decade}{DECADE_SUFFIX}" for decade in sorted(decades, reverse=True)
        ],
    }


def bulk_update(user, media_type, instance_ids, action, value=None):
    """Apply one change to several entries of a user. Return how many changed.

    Every entry is saved on its own so status side effects (dates, rereads,
    history, seasons following their show) behave exactly like a single edit.
    """
    model = apps.get_model(app_label="app", model_name=media_type)
    medias = model.objects.filter(user=user, id__in=instance_ids).select_related(
        "item",
    )

    count = 0
    for media in medias:
        if action == "delete":
            media.delete()
        elif action == "status":
            # Same dates and rereads as a single explicit change.
            target = media.status_target(value)
            if target is not None and target.status == value:
                continue
            media.change_status(value)
        elif action == "score":
            media.score = value
            media.save()
        count += 1

    logger.info("Bulk %s applied to %s %s entries", action, count, media_type)
    return count


def parse_bulk_value(action, params):
    """Return the value a bulk action applies, from the submitted params.

    Raise ValueError when it is not a valid status or score. Clearing a score
    and deleting need no value and return None.
    """
    if action == "status":
        value = params.get("status_value")
        if value not in Status.values:
            msg = "Unknown status"
            raise ValueError(msg)
        return value

    raw_score = (params.get("score_value") or "").strip()
    if action != "score" or not raw_score:
        return None
    value = float(raw_score)
    if not 0 <= value <= MAX_SCORE:
        msg = "Invalid score"
        raise ValueError(msg)
    return value


def get_unrated(user, media_types):
    """Return finished entries without a score, most recently finished first."""
    entries = []
    for media_type in media_types:
        if media_type == MediaTypes.EPISODE.value:
            continue
        queryset = get_filtered_queryset(
            user,
            media_type,
            MediaStatusChoices.COMPLETED,
            "",
            ListFilters(unrated=True),
        )
        entries.extend(queryset)

    entries.sort(
        key=lambda media: media.end_date or media.created_at,
        reverse=True,
    )
    return entries
