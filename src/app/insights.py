"""Statistics that rely on the provider metadata stored on items.

Watch time, genre, decade and per-period charts, top studios and people,
the drill-down behind every chart, and the year and month wrap-ups.
"""

import calendar
import datetime
import logging
from collections import Counter, defaultdict
from dataclasses import dataclass

from django.apps import apps
from django.utils import timezone

from app import config
from app import statistics as stats
from app.models import Episode, Item, MediaTypes, Status
from app.templatetags import app_tags

logger = logging.getLogger(__name__)

TOP_GENRES = 15
TOP_NAMES = 8
MAX_MONTHS = 36
MONTHS_IN_YEAR = 12
DECADE_LENGTH = 10
TOP_RATED_SCORE = 9
TOP_RATED_LIMIT = 12
WRAPUP_GENRES = 5
MIN_BINGE_EPISODES = 2

# media types whose progress is a number of runtime-long episodes
EPISODIC_TYPES = (MediaTypes.ANIME.value,)

# people roles grouped into the lists shown on the statistics page
PEOPLE_LISTS = (
    ("Actors", ("actor",)),
    ("Directors and creators", ("director", "creator")),
    ("Authors", ("author",)),
    ("Designers", ("designer",)),
)
# how the companies of each media type are called
STUDIO_LABELS = {
    MediaTypes.GAME.value: "Developers",
    MediaTypes.BOOK.value: "Publishers",
    MediaTypes.COMIC.value: "Publishers",
    MediaTypes.BOARDGAME.value: "Publishers",
}
DEFAULT_STUDIO_LABEL = "Studios"


@dataclass
class Entry:
    """One tracked title inside the selected period."""

    media: object
    media_type: str
    item: Item
    status: str
    score: float | None
    finished: datetime.datetime | None


@dataclass
class Play:
    """An amount of watch or play time, dated when it is known."""

    media_type: str
    item: Item
    date: datetime.datetime | None
    minutes: int
    units: int = 1


def _local(value):
    """Return a datetime in the current timezone."""
    return timezone.localtime(value) if value else None


def collect_entries(user_media, *, include_seasons=False):
    """Flatten the querysets of get_user_media into entries.

    Seasons are left out by default: their show stands for them, which keeps
    a show from being counted once per season.
    """
    entries = []
    for media_type, queryset in user_media.items():
        if media_type == MediaTypes.SEASON.value and not include_seasons:
            continue
        for media in queryset:
            finished = (
                media.end_date if media.status == Status.COMPLETED.value else None
            )
            entries.append(
                Entry(
                    media=media,
                    media_type=media_type,
                    item=media.item,
                    status=media.status,
                    score=media.score,
                    finished=_local(finished),
                ),
            )
    return entries


def collect_plays(user, user_media, start_date, end_date):
    """Return the watch and play time of the period.

    Episodes and movies are dated individually. Anime and games only store a
    running total, which is attributed to the day they were finished or last
    progressed.
    """
    plays = []
    active_types = user.get_active_media_types()

    if MediaTypes.TV.value in active_types or MediaTypes.SEASON.value in active_types:
        episodes = Episode.objects.filter(
            related_season__user=user,
            skipped=False,
        ).select_related(
            "item",
            "related_season__item",
            "related_season__related_tv__item",
        )
        if start_date is not None and end_date is not None:
            episodes = episodes.filter(end_date__range=(start_date, end_date))

        for episode in episodes:
            season_item = episode.related_season.item
            tv_item = episode.related_season.related_tv.item
            minutes = (
                episode.item.runtime_minutes
                or season_item.runtime_minutes
                or tv_item.runtime_minutes
                or 0
            )
            plays.append(
                Play(MediaTypes.TV.value, tv_item, _local(episode.end_date), minutes),
            )

    for media in user_media.get(MediaTypes.MOVIE.value, []):
        if media.status != Status.COMPLETED.value:
            continue
        plays.append(
            Play(
                MediaTypes.MOVIE.value,
                media.item,
                _local(media.end_date),
                media.item.runtime_minutes or 0,
            ),
        )

    plays.extend(_running_total_plays(user_media, start_date, end_date))
    return plays


def _running_total_plays(user_media, start_date, end_date):
    """Return the plays of media that only store a running total."""
    plays = []
    for media_type in (*EPISODIC_TYPES, MediaTypes.GAME.value):
        for media in user_media.get(media_type, []):
            if not media.progress:
                continue
            if media_type == MediaTypes.GAME.value:
                minutes = media.progress
            else:
                minutes = media.progress * (media.item.runtime_minutes or 0)
            date = media.end_date or media.progressed_at or media.start_date
            if date and start_date is not None and not start_date <= date <= end_date:
                # active in the period but last touched outside of it: the
                # time still counts, without landing in a month of its own
                date = None
            plays.append(
                Play(media_type, media.item, _local(date), minutes, media.progress),
            )
    return plays


def get_watch_time(plays):
    """Return the total hours and their split by media type."""
    minutes_by_type = Counter()
    for play in plays:
        minutes_by_type[play.media_type] += play.minutes

    by_type = [
        {
            "media_type": media_type,
            "label": app_tags.media_type_readable(media_type),
            "hours": round(minutes / 60),
            "color": config.get_stats_color(media_type),
        }
        for media_type, minutes in minutes_by_type.most_common()
        if minutes >= 30  # noqa: PLR2004 rounds to at least an hour
    ]
    total_minutes = sum(minutes_by_type.values())
    return {
        "total_hours": round(total_minutes / 60),
        "total_days": round(total_minutes / 60 / 24, 1),
        "by_type": by_type,
    }


def _stacked_chart(labels, counts_by_type, keys=None):
    """Build Chart.js stacked bar data from {media_type: {label: value}}.

    ``keys`` are the raw values behind each label, sent back by the
    drill-down when a bar is clicked.
    """
    return {
        "labels": labels,
        "keys": keys or labels,
        "datasets": [
            {
                "label": app_tags.media_type_readable(media_type),
                "media_type": media_type,
                "data": [counts.get(label, 0) for label in keys or labels],
                "background_color": config.get_stats_color(media_type),
            }
            for media_type, counts in counts_by_type.items()
        ],
    }


def get_genre_chart(entries):
    """Return the most common genres, stacked by media type."""
    totals = Counter()
    by_type = defaultdict(Counter)
    for entry in entries:
        for genre in entry.item.genres or []:
            totals[genre] += 1
            by_type[entry.media_type][genre] += 1

    labels = [genre for genre, _ in totals.most_common(TOP_GENRES)]
    return _stacked_chart(labels, by_type)


def get_decade_chart(entries):
    """Return how many titles were released in each decade."""
    by_type = defaultdict(Counter)
    decades = set()
    for entry in entries:
        if not entry.item.release_date:
            continue
        decade = entry.item.release_date.year // DECADE_LENGTH * DECADE_LENGTH
        decades.add(decade)
        by_type[entry.media_type][decade] += 1

    keys = sorted(decades)
    return _stacked_chart([f"{decade}s" for decade in keys], by_type, keys)


def _month_keys(dates, start_date, end_date):
    """Return the (year, month) buckets to chart, oldest first."""
    if start_date is not None and end_date is not None:
        first = _local(start_date).date().replace(day=1)
        last = _local(end_date).date().replace(day=1)
    elif dates:
        first = min(dates).date().replace(day=1)
        last = max(dates).date().replace(day=1)
    else:
        return []

    keys = []
    current = last
    while current >= first and len(keys) < MAX_MONTHS:
        keys.append((current.year, current.month))
        year, month = (
            (current.year - 1, MONTHS_IN_YEAR)
            if current.month == 1
            else (current.year, current.month - 1)
        )
        current = current.replace(year=year, month=month)
    return keys[::-1]


def get_period_charts(entries, plays, start_date, end_date):
    """Return the titles finished and hours spent per month and per year."""
    finished = [entry for entry in entries if entry.finished]
    dated_plays = [play for play in plays if play.date]
    dates = [entry.finished for entry in finished] + [play.date for play in dated_plays]

    month_keys = _month_keys(dates, start_date, end_date)
    month_labels = [
        f"{calendar.month_abbr[month]} {year}" for year, month in month_keys
    ]
    month_ids = [f"{year}-{month:02d}" for year, month in month_keys]
    year_keys = sorted({date.year for date in dates})

    titles_month = defaultdict(Counter)
    titles_year = defaultdict(Counter)
    for entry in finished:
        date = entry.finished
        titles_month[entry.media_type][f"{date.year}-{date.month:02d}"] += 1
        titles_year[entry.media_type][date.year] += 1

    minutes_month = defaultdict(Counter)
    minutes_year = defaultdict(Counter)
    for play in dated_plays:
        date = play.date
        minutes_month[play.media_type][f"{date.year}-{date.month:02d}"] += play.minutes
        minutes_year[play.media_type][date.year] += play.minutes

    def to_hours(minutes_by_type):
        return {
            media_type: {key: round(minutes / 60, 1) for key, minutes in counts.items()}
            for media_type, counts in minutes_by_type.items()
        }

    return {
        "month": {
            "titles": _stacked_chart(month_labels, titles_month, month_ids),
            "hours": _stacked_chart(month_labels, to_hours(minutes_month), month_ids),
        },
        "year": {
            "titles": _stacked_chart(
                [str(year) for year in year_keys],
                titles_year,
                year_keys,
            ),
            "hours": _stacked_chart(
                [str(year) for year in year_keys],
                to_hours(minutes_year),
                year_keys,
            ),
        },
    }


def get_top_lists(entries):
    """Return the studios and people behind the most titles."""
    studios = defaultdict(Counter)
    people = defaultdict(Counter)
    for entry in entries:
        label = STUDIO_LABELS.get(entry.media_type, DEFAULT_STUDIO_LABEL)
        for studio in entry.item.studios or []:
            studios[label][studio] += 1
        for person in entry.item.people or []:
            people[person.get("role")][person.get("name")] += 1

    lists = [
        {
            "title": label,
            "param": "studio",
            "entries": [
                {"name": name, "count": count}
                for name, count in counter.most_common(TOP_NAMES)
            ],
        }
        for label, counter in sorted(studios.items())
    ]
    for title, roles in PEOPLE_LISTS:
        counter = Counter()
        for role in roles:
            counter.update(people.get(role, {}))
        if counter:
            lists.append(
                {
                    "title": title,
                    "param": "person",
                    "entries": [
                        {"name": name, "count": count}
                        for name, count in counter.most_common(TOP_NAMES)
                    ],
                },
            )
    return lists


def get_insights(user, user_media, start_date, end_date):
    """Return everything the statistics page shows from item metadata."""
    entries = collect_entries(user_media)
    plays = collect_plays(user, user_media, start_date, end_date)
    return {
        "watch_time": get_watch_time(plays),
        "genre_chart": get_genre_chart(entries),
        "decade_chart": get_decade_chart(entries),
        "period_charts": get_period_charts(entries, plays, start_date, end_date),
        "top_lists": get_top_lists(entries),
    }


# drill-down filters that describe the title itself; charts built on them
# leave seasons out, the status and score charts count them
TITLE_FILTERS = ("genre", "decade", "month", "year", "studio", "person")


def includes_seasons(params):
    """Return whether a drill-down should list seasons next to their shows."""
    media_type = params.get("type")
    if media_type:
        return media_type == MediaTypes.SEASON.value
    return not any(params.get(key) for key in TITLE_FILTERS)


# what each drill-down filter keeps, keyed by its query param
FILTER_LABELS = {
    "type": "Type",
    "status": "Status",
    "score": "Score",
    "genre": "Genre",
    "decade": "Released in the",
    "month": "Finished in",
    "year": "Finished in",
    "studio": "By",
    "person": "With",
}


def _matches(entry, key, value):  # noqa: PLR0911 one branch per filter
    """Return whether an entry passes one drill-down filter."""
    if key == "type":
        return entry.media_type == value
    if key == "status":
        return entry.status == value
    if key == "score":
        return entry.score is not None and str(int(entry.score)) == value
    if key == "genre":
        return value in (entry.item.genres or [])
    if key == "decade":
        release_date = entry.item.release_date
        return bool(
            release_date
            and str(release_date.year // DECADE_LENGTH * DECADE_LENGTH) == value,
        )
    if key == "month":
        finished = entry.finished
        return bool(finished and f"{finished.year}-{finished.month:02d}" == value)
    if key == "year":
        return bool(entry.finished and str(entry.finished.year) == value)
    if key == "studio":
        return value in (entry.item.studios or [])
    if key == "person":
        return any(person.get("name") == value for person in entry.item.people or [])
    return True


def filter_entries(entries, params):
    """Return the entries behind a chart segment and a readable description.

    ``params`` are query params; the ones in FILTER_LABELS narrow the result.
    """
    active = {
        key: value for key, value in params.items() if key in FILTER_LABELS and value
    }
    matched = [
        entry
        for entry in entries
        if all(_matches(entry, key, value) for key, value in active.items())
    ]

    description = []
    for key, value in active.items():
        if key == "type":
            text = app_tags.media_type_readable(value)
        elif key == "status":
            text = Status(value).label if value in Status.values else value
        elif key == "decade":
            text = f"{value}s"
        elif key == "month":
            year, month = value.split("-")
            text = f"{calendar.month_name[int(month)]} {year}"
        else:
            text = value
        description.append({"label": FILTER_LABELS[key], "value": text})

    matched.sort(
        key=lambda entry: (
            -(float(entry.score) if entry.score is not None else -1),
            str(entry.item.title).lower(),
        ),
    )
    return matched, description


def get_period(year, month=None):
    """Return the aware start and end datetimes of a year or a month."""
    start_month = month or 1
    end_month = month or MONTHS_IN_YEAR
    start = datetime.datetime(year, start_month, 1)  # noqa: DTZ001 made aware below
    last_day = calendar.monthrange(year, end_month)[1]
    end = datetime.datetime.combine(
        datetime.date(year, end_month, last_day),
        datetime.time.max,
    )
    return timezone.make_aware(start), timezone.make_aware(end)


def _item_card(entry):
    """Return what the wrap-up shows for one entry."""
    return {
        "item": entry.item,
        "media_type": entry.media_type,
        "score": entry.score,
        "date": entry.finished,
    }


def _busiest(plays, entries, month):
    """Return the busiest and quietest month of a year, or day of a month."""
    activity = Counter()
    for play in plays:
        if play.date:
            activity[play.date.day if month else play.date.month] += 1
    for entry in entries:
        # episodes and movies are plays already, the rest counts when finished
        if entry.finished and entry.media_type not in (
            MediaTypes.TV.value,
            MediaTypes.MOVIE.value,
        ):
            activity[entry.finished.day if month else entry.finished.month] += 1

    if not activity:
        return None, None

    def label(key):
        return (
            f"{calendar.month_name[month]} {key}" if month else calendar.month_name[key]
        )

    # ties go to the earliest month or day
    best_key, best_count = min(
        activity.items(),
        key=lambda pair: (-pair[1], pair[0]),
    )
    best = {"label": label(best_key), "count": best_count}
    if month:
        return best, None

    # the quietest month that still had something in it; months with nothing
    # (often the ones still to come) would otherwise always win
    worst_key, worst_count = min(
        activity.items(),
        key=lambda pair: (pair[1], pair[0]),
    )
    if worst_key == best_key:
        return best, None
    return best, {"label": label(worst_key), "count": worst_count}


def _longest_binge(plays):
    """Return the most episodes of one show watched in a single day."""
    days = defaultdict(lambda: {"count": 0, "minutes": 0})
    for play in plays:
        if play.media_type != MediaTypes.TV.value or not play.date:
            continue
        day = days[(play.item.id, play.date.date())]
        day["item"] = play.item
        day["date"] = play.date.date()
        day["count"] += 1
        day["minutes"] += play.minutes

    if not days:
        return None
    binge = max(days.values(), key=lambda day: (day["count"], day["minutes"]))
    if binge["count"] < MIN_BINGE_EPISODES:
        return None
    binge["hours"] = round(binge["minutes"] / 60, 1)
    return binge


def get_wrapup(user, year, month=None):
    """Return the wrap-up of a year, or of one month of it."""
    start_date, end_date = get_period(year, month)
    user_media, media_count = stats.get_user_media(user, start_date, end_date)
    entries = collect_entries(user_media)
    plays = collect_plays(user, user_media, start_date, end_date)

    finished = sorted(
        (
            entry
            for entry in entries
            if entry.finished and start_date <= entry.finished <= end_date
        ),
        key=lambda entry: entry.finished,
    )

    finished_by_type = Counter(entry.media_type for entry in finished)
    totals = [
        {
            "media_type": media_type,
            "label": app_tags.media_type_readable_plural(media_type)
            if count != 1
            else app_tags.media_type_readable(media_type),
            "count": count,
            "color": config.get_stats_color(media_type),
        }
        for media_type, count in finished_by_type.most_common()
    ]

    genres = Counter()
    for entry in entries:
        genres.update(entry.item.genres or [])
    top_genres = [
        {"name": name, "count": count}
        for name, count in genres.most_common(WRAPUP_GENRES)
    ]
    if top_genres:
        top_count = top_genres[0]["count"]
        for genre in top_genres:
            genre["percent"] = round(genre["count"] / top_count * 100)

    rated = sorted(
        (entry for entry in entries if entry.score is not None),
        key=lambda entry: (-float(entry.score), str(entry.item.title).lower()),
    )
    top_rated = [entry for entry in rated if entry.score >= TOP_RATED_SCORE]
    if not top_rated:
        top_rated = rated[: TOP_RATED_LIMIT // 2]

    best, worst = _busiest(plays, finished, month)
    episodes_watched = sum(
        1 for play in plays if play.media_type == MediaTypes.TV.value
    )

    return {
        "year": year,
        "month": month,
        "month_name": calendar.month_name[month] if month else None,
        "title": f"{calendar.month_name[month]} {year}" if month else str(year),
        "start_date": start_date,
        "end_date": end_date,
        "is_empty": not entries and not plays,
        "titles_tracked": media_count["total"],
        "titles_finished": len(finished),
        "totals": totals,
        "watch_time": get_watch_time(plays),
        "episodes_watched": episodes_watched,
        "consumption": [
            stat
            for stat in stats.get_consumption_stats(user_media, media_count)
            # a movie watched is a movie finished, already in the totals
            if stat["media_type"] != MediaTypes.MOVIE.value
        ],
        "first": _item_card(finished[0]) if finished else None,
        "last": _item_card(finished[-1]) if len(finished) > 1 else None,
        "top_genres": top_genres,
        "best": best,
        "worst": worst,
        "binge": _longest_binge(plays),
        "top_rated": [_item_card(entry) for entry in top_rated[:TOP_RATED_LIMIT]],
        "average_score": (
            round(sum(float(entry.score) for entry in rated) / len(rated), 1)
            if rated
            else None
        ),
    }


def get_share_data(wrapup):
    """Return the plain values drawn on the shareable wrap-up image."""
    stats_line = [
        {"value": wrapup["titles_finished"], "label": "finished"},
        {"value": wrapup["watch_time"]["total_hours"], "label": "hours"},
    ]
    if wrapup["episodes_watched"]:
        stats_line.append({"value": wrapup["episodes_watched"], "label": "episodes"})
    if wrapup["average_score"]:
        stats_line.append({"value": wrapup["average_score"], "label": "avg score"})

    return {
        "title": f"{wrapup['title']} wrap-up",
        "stats": stats_line,
        "totals": [
            f"{total['count']} {total['label'].lower()}" for total in wrapup["totals"]
        ],
        "genres": [genre["name"] for genre in wrapup["top_genres"]],
        "posters": [
            {"title": str(card["item"].title), "image": card["item"].image}
            for card in wrapup["top_rated"][:6]
        ],
        "binge": (
            f"Longest binge: {wrapup['binge']['count']} episodes of "
            f"{wrapup['binge']['item'].title} in a day"
            if wrapup["binge"]
            else ""
        ),
        "filename": f"yamtrack-wrapup-{wrapup['title'].lower().replace(' ', '-')}.png",
    }


def get_wrapup_periods(user, year):
    """Return the years with any activity and the months of the given year."""
    years = set()
    for media_type in user.get_active_media_types():
        if media_type in (MediaTypes.TV.value, MediaTypes.SEASON.value):
            continue
        model = apps.get_model(app_label="app", model_name=media_type)
        years.update(
            date.year
            for date in model.objects.filter(
                user=user,
                end_date__isnull=False,
            ).dates("end_date", "year")
        )
    years.update(
        date.year
        for date in Episode.objects.filter(
            related_season__user=user,
            end_date__isnull=False,
        ).dates("end_date", "year")
    )
    years.add(year)
    today = timezone.localdate()
    last_month = MONTHS_IN_YEAR if year < today.year else today.month
    return {
        "years": sorted(years, reverse=True),
        "months": [
            {"number": number, "name": calendar.month_abbr[number]}
            for number in range(1, last_month + 1)
        ]
        if year <= today.year
        else [],
    }
