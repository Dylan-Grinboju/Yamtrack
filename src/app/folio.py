"""Folio's projections of the existing tracker, calendar and custom lists."""

from collections import Counter
from dataclasses import dataclass, replace
from datetime import date

from django.apps import apps
from django.core.paginator import Paginator
from django.db.models import Count, Exists, F, Max, OuterRef, Prefetch, Q, Window
from django.db.models.functions import RowNumber
from django.http import Http404
from django.utils import timezone

from app import library
from app.models import (
    TV,
    Book,
    BookFollow,
    Episode,
    Item,
    MediaTypes,
    Season,
    Sources,
    Status,
)
from events.models import Event, SentinelDatetime
from lists.models import CustomList, CustomListItem
from users.themes import get_theme

TABS = {"tv": "TV", "movie": "Movies", "book": "Books", "game": "Games"}
LABELS = {
    "tv": ("Watching", "Watchlist", "Completed", "Dropped"),
    "movie": ("Watching", "Watchlist", "Watched", "Dropped"),
    "book": ("Reading", "Backlog", "Finished", "DNF"),
    "game": ("Playing", "Backlog", "Beaten", "Archived"),
}
NEXT = "Next to read"
CAUGHT = "Caught up"
CAPACITY = 5
ACTIVE = (Status.PLANNING, Status.IN_PROGRESS)


def states(kind):
    """Rename stored states per medium without altering import or history values."""
    active, backlog, done, dropped = LABELS[kind]
    result = {Status.IN_PROGRESS: active, Status.PLANNING: backlog}
    if kind == "movie":
        result = {Status.PLANNING: backlog, Status.IN_PROGRESS: active}
    return {
        **result,
        Status.PAUSED: "Paused",
        Status.COMPLETED: done,
        Status.DROPPED: dropped,
    }


def current_book(user):
    """Pick one read even if a previous import contains several in progress."""
    return (
        Book.objects.filter(user=user, status=Status.IN_PROGRESS)
        .select_related("item")
        .order_by(F("start_date").desc(nulls_last=True), "-pk")
        .first()
    )


def picks(user):
    """Return the user's handpicked books in insertion order."""
    return (
        Book.objects.filter(
            user=user,
            status=Status.PLANNING,
            readingpick__isnull=False,
        )
        .select_related("item")
        .order_by("readingpick__id")
    )


def reading_shelf(user):
    """Share five places between the active book and the queue."""
    current = current_book(user)
    capacity = CAPACITY - int(current is not None)
    queue = list(picks(user)[:capacity])
    return {
        "current_book": current,
        "queue": queue,
        "capacity": capacity,
        "available": max(0, capacity - len(queue)),
    }


def upcoming_episodes(user, shows):
    """Select unseen episodes from calendar data, matching source as well as ID.

    A missing Season tracking row is valid for a premiere. Skips, repeats and
    completed seasons must not make an episode appear twice or return to Home.
    """
    now = timezone.now()
    keys = {(show.item.source, show.item.media_id): show for show in shows}
    if not keys:
        return
    watched = Episode.objects.filter(
        related_season__user=user,
        related_season__item_id=OuterRef("item_id"),
        item__episode_number=OuterRef("content_number"),
    )
    blocked = Season.objects.filter(
        user=user,
        item__source=OuterRef("item__source"),
        item__media_id=OuterRef("item__media_id"),
        item__season_number__gt=0,
    ).filter(
        Q(item_id=OuterRef("item_id"), status=Status.COMPLETED)
        | Q(
            status__in=[Status.DROPPED, Status.PAUSED],
            item__season_number__lte=OuterRef("item__season_number"),
        )
    )
    # A partial import may start mid-series. Keep gaps in tracked seasons, but
    # don't offer an entirely untracked earlier season as the next premiere.
    tracked = Season.objects.filter(user=user, item_id=OuterRef("item_id"))
    later_watch = Episode.objects.filter(
        related_season__user=user,
        item__source=OuterRef("item__source"),
        item__media_id=OuterRef("item__media_id"),
        item__season_number__gt=OuterRef("item__season_number"),
        skipped=False,
    )
    unseen = (
        Event.objects.filter(
            ~Exists(watched),
            ~Exists(blocked),
            Exists(tracked) | ~Exists(later_watch),
            item__media_type=MediaTypes.SEASON,
            item__season_number__gt=0,
            item__media_id__in=[key[1] for key in keys],
            content_number__gt=0,
            datetime__lt=SentinelDatetime.max_datetime(),
        )
        .select_related("item")
        .order_by()
    )
    # Limit each result set in SQL. Don't load years of unseen episodes to
    # display one next episode and one upcoming release per show.
    for attr, query, order in (
        (
            "next_up",
            unseen.filter(datetime__lte=now),
            ["item__season_number", "content_number"],
        ),
        (
            "upcoming",
            unseen.filter(datetime__gt=now),
            ["datetime", "item__season_number", "content_number"],
        ),
    ):
        first = Window(
            RowNumber(),
            partition_by=["item__source", "item__media_id"],
            order_by=order,
        )
        for event in query.annotate(position=first).filter(position=1):
            show = keys.get((event.item.source, event.item.media_id))
            if show:
                event.code = (
                    f"S{event.item.season_number:02} E{event.content_number:02}"
                )
                setattr(show, attr, event)


def shows_for(user):
    """Use watched activity to order shows and distinguish waiting from unstarted."""
    shows = list(
        TV.objects.filter(user=user, status__in=ACTIVE)
        .select_related("item")
        .annotate(
            last_play=Max(
                "seasons__episodes__end_date",
                filter=Q(seasons__episodes__skipped=False),
            ),
            has_watches=Exists(
                Episode.objects.filter(
                    related_season__related_tv=OuterRef("pk"), skipped=False
                )
            ),
        )
        .order_by("-created_at")
    )
    for show in shows:
        show.next_up = show.upcoming = None
    upcoming_episodes(user, shows)
    for show in shows:
        show.caught_up = (
            show.status == Status.IN_PROGRESS and not show.next_up and show.has_watches
        )
    return sorted(shows, key=lambda s: s.last_play or s.created_at, reverse=True)


@dataclass
class Release:
    """One upcoming release, even when several episodes air on the same day."""

    item: Item | dict
    date: date
    code: str = ""


def _followed_releases(user, by_item):
    """Add future catalog books once, preferring existing library entries."""
    today = timezone.localdate().isoformat()
    books = {}
    for dates in BookFollow.objects.filter(user=user).values_list(
        "upcoming", flat=True
    ):
        for book in dates:
            if book["release_date"] > today:
                books[book["media_id"]] = book
    if not books:
        return
    tracked = Book.objects.filter(
        user=user, item__source=Sources.HARDCOVER, item__media_id__in=books
    ).select_related("item")
    tracked_ids = set()
    for entry in tracked:
        tracked_ids.add(entry.item.media_id)
        book = books[entry.item.media_id]
        if entry.status in ACTIVE:
            by_item.setdefault(
                entry.item_id,
                Release(entry.item, date.fromisoformat(book["release_date"])),
            )
    for key, book in books.items():
        if key in tracked_ids:
            continue
        authors = ", ".join(author["name"] for author in book["authors"])
        by_item[key] = Release(book, date.fromisoformat(book["release_date"]), authors)


def releases(user, kind):
    """Use the user's own active records and fall back to stored provider dates."""
    model = apps.get_model("app", kind)
    records = model.objects.filter(user=user, status__in=ACTIVE)
    now = timezone.now()
    events = (
        Event.objects.filter(
            item_id__in=records.values("item_id"),
            datetime__gt=now,
            datetime__lt=SentinelDatetime.max_datetime(),
        )
        .select_related("item")
        .order_by("datetime")
    )
    by_item = {}
    for event in events:
        by_item.setdefault(
            event.item_id, Release(event.item, timezone.localdate(event.datetime))
        )
    dated = Item.objects.filter(
        pk__in=records.values("item_id"), release_date__gt=timezone.localdate()
    )
    for item in dated:
        by_item.setdefault(item.pk, Release(item, item.release_date))
    if kind == "book":
        _followed_releases(user, by_item)
    return sorted(by_item.values(), key=lambda r: r.date)


def tv_releases(shows):
    """Keep the film, book and game release format for series premieres."""
    upcoming = [
        Release(
            show.item, timezone.localdate(show.upcoming.datetime), show.upcoming.code
        )
        for show in shows
        if show.upcoming
    ]
    return sorted(upcoming, key=lambda r: r.date)


def home(user):
    """Build distinct sections for enabled media types without provider calls."""
    enabled = user.get_enabled_media_types()
    shows = shows_for(user) if "tv" in enabled else []
    ready = [show for show in shows if show.next_up]
    groups = {}
    for kind, label in TABS.items():
        if kind in enabled:
            rows = tv_releases(shows) if kind == "tv" else releases(user, kind)
            groups[kind] = {"label": label, "items": rows[:4]}
    return {
        "folio_home": True,
        "continuing": [s for s in ready if s.next_up.content_number != 1],
        "premieres": [s for s in ready if s.next_up.content_number == 1],
        "current_book": current_book(user) if "book" in enabled else None,
        "release_groups": groups,
        "choices": states("book"),
    }


def collections(user, kind):
    """Fetch two covers per list. Do not load an entire library for shortcuts."""
    covers = (
        CustomListItem.objects.filter(item__media_type=kind)
        .select_related("item")
        .order_by("-date_added")[:2]
    )
    accessible = CustomList.objects.filter(
        Q(owner=user) | Q(collaborators=user)
    ).distinct()
    return list(
        CustomList.objects.filter(pk__in=accessible.values("pk"))
        .annotate(matching=Count("items", filter=Q(items__media_type=kind)))
        .prefetch_related(
            Prefetch("customlistitem_set", queryset=covers, to_attr="covers"),
            "collaborators",
        )
        .order_by("-matching", "name")
    )


def use_library(request, owner, kind):
    """Leave public profiles, the full table and older themes on their own views."""
    return (
        request.user == owner
        and get_theme(owner).layout == "folio"
        and kind in TABS
        and not request.GET.get("detailed")
        and (
            not request.headers.get("HX-Request")
            or request.headers.get("X-Soft-Navigation")
        )
    )


def _state_counts(rows, subset, base, extra):
    """Count a repeated title only once within each state."""
    counts = dict(
        rows.exclude(pk__in=subset)
        .order_by()
        .values("status")
        .annotate(total=Count("item_id", distinct=True))
        .values_list("status", "total")
    )
    if base:
        counts[extra] = (
            rows.filter(pk__in=subset).order_by().values("item_id").distinct().count()
        )
    return Counter(counts)


def _special_state(ctx, user, kind):
    """Separate the two derived states from their underlying statuses."""
    if kind == "book":
        ctx.update(reading_shelf(user))
        return NEXT, Status.PLANNING, {book.pk for book in ctx["queue"]}
    if kind == "tv":
        shows = shows_for(user)
        ctx["episodes"] = {show.pk: show for show in shows}
        return CAUGHT, Status.IN_PROGRESS, {show.pk for show in shows if show.caught_up}
    return None, None, set()


def _release_state(request, ctx, kind, filters, rows):
    """Show upcoming books as a permanent filter alongside the reading states."""
    selected = request.GET.get("view") == "Coming soon"
    include_follows = kind == "book" and not ctx["collection"]
    if not selected and not include_follows:
        return
    upcoming = (
        tv_releases(ctx["episodes"].values())
        if kind == "tv"
        else releases(request.user, kind)
    )
    if ctx["collection"]:
        members = set(rows.values_list("item_id", flat=True))
        upcoming = [
            r for r in upcoming if isinstance(r.item, Item) and r.item.pk in members
        ]
    search = request.GET.get("search", "")
    if include_follows:
        # Catalog announcements have no database row to filter. Scope them
        # once for the tab count, random picker and paginated results.
        years = filters.year_range()
        upcoming = [
            r
            for r in upcoming
            if isinstance(r.item, Item)
            or (
                search.casefold() in r.item["title"].casefold()
                and (not years or years[0] <= r.date.year <= years[1])
                and (not filters.genre or filters.genre in r.item["genres"])
            )
        ]
    dates = {r.item.pk: r for r in upcoming if isinstance(r.item, Item)}
    entries = set(
        rows.filter(status__in=ACTIVE, item_id__in=dates).values_list("pk", flat=True)
    )
    # Count the rows the tab lists: tracked titles through the same latest-entry
    # query as the results, plus announcements that are not in the library.
    tracked = library.get_filtered_queryset(
        request.user,
        kind,
        "All",
        search,
        replace(filters, only_entries=entries, exclude_entries=None),
    )
    announced = (
        sum(not isinstance(r.item, Item) for r in upcoming) if include_follows else 0
    )
    ctx["states"].append(("Coming soon", "Coming soon", tracked.count() + announced))
    if not selected:
        return
    ctx["active"] = "Coming soon"
    if include_follows:
        ctx["book_releases"] = upcoming
        ctx["follows"] = (
            BookFollow.objects.filter(user=request.user)
            .defer("upcoming")
            .order_by("name")
        )
    ctx["dates"] = dates
    filters.only_entries = entries
    filters.exclude_entries = None


def scope(request, kind, filters, status):
    """Apply private list and derived-state filters to the existing library query."""
    user = request.user
    groups = collections(user, kind)
    selected = None
    wanted = request.GET.get("collection")
    if wanted:
        selected = next((group for group in groups if str(group.pk) == wanted), None)
        if selected is None:
            raise Http404
        filters.item_ids = selected.items.filter(media_type=kind).values("pk")
    model = apps.get_model("app", kind)
    rows = model.objects.filter(user=user)
    if filters.item_ids is not None:
        rows = rows.filter(item_id__in=filters.item_ids)
    choices = states(kind)
    ctx = {
        "collections": [g for g in groups if g.matching],
        "collection_ids": [g.pk for g in groups],
        "collection": selected,
        "choices": choices,
        "folio": True,
        "total": rows.order_by().values("item_id").distinct().count(),
        "tab_label": TABS[kind],
    }
    active = status
    extra, base, subset = _special_state(ctx, user, kind)
    counts = _state_counts(rows, subset, base, extra)
    if extra:
        choices = list(choices.items())
        choices.insert(1 if kind == "book" else 2, (extra, extra))
        choices = dict(choices)
        if request.GET.get("view") == extra:
            filters.only_entries = subset
            active = extra
        elif status == base:
            filters.exclude_entries = subset
    ctx["states"] = [(key, label, counts[key]) for key, label in choices.items()]
    ctx["active"] = active
    _release_state(request, ctx, kind, filters, rows)
    ctx["finish_label"] = states(kind)[Status.COMPLETED]
    if (
        selected
        and ctx["active"] == "All"
        and not (filters.genre or filters.year or filters.unrated)
    ):
        ctx["untracked"] = selected.items.filter(
            media_type=kind,
            title__icontains=request.GET.get("search", ""),
        ).exclude(pk__in=rows.values("item_id"))
    return ctx


def book_release_page(user, upcoming, filters, search, page):
    """Paginate tracked books and untracked announcements together by date."""
    entries = library.get_filtered_queryset(user, "book", "All", search, filters)
    tracked = {entry.item_id: entry for entry in entries}
    matches = []
    for release in upcoming:
        if isinstance(release.item, Item):
            if release.item.pk in tracked:
                matches.append(tracked[release.item.pk])
        else:
            matches.append(release)
    return Paginator(matches, library.ITEMS_PER_PAGE).get_page(page)


def decorate(request, context):
    """Apply the same state labels and episode information in both layouts."""
    page = context["media_list"]
    kind = context["media_type"]
    context["overview"] = (
        kind == "book"
        and context["active"] == "All"
        and not (
            context["collection"]
            or request.GET.get("search")
            or context["filters"].as_params()
            or request.GET.get("layout")
        )
    )
    context["grid"] = context["current_layout"] == "grid" and not (
        context["overview"] or (kind == "tv" and not request.GET.get("layout"))
    )
    picked = {book.pk for book in context.get("queue", [])}
    visible = [entry.item_id for entry in page if not isinstance(entry, Release)]
    if context["overview"]:
        visible.extend(book.item_id for book in context["queue"])
        if context["current_book"]:
            visible.append(context["current_book"].item_id)
    context["member_ids"] = set(
        CustomListItem.objects.filter(
            custom_list_id__in=context["collection_ids"],
            item_id__in=visible,
        ).values_list("item_id", flat=True)
    )
    for entry in page:
        if isinstance(entry, Release):
            continue
        entry.label = context["choices"][entry.status]
        entry.release = context.get("dates", {}).get(entry.item_id)
        if kind == "book" and entry.pk in picked:
            entry.label = NEXT
        if kind == "tv" and (show := context["episodes"].get(entry.pk)):
            entry.next_up = show.next_up
            entry.upcoming = show.upcoming
            if show.caught_up:
                entry.label = CAUGHT
