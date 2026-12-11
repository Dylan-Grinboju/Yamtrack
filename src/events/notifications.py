import logging
from datetime import UTC

import apprise
from django.apps import apps
from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.db.models import Q
from django.utils import timezone

from app.models import TV, Anime, MediaTypes, Season, Status
from app.providers import services
from app.templatetags import app_tags
from events.models import INACTIVE_TRACKING_STATUSES, Event

logger = logging.getLogger(__name__)

RELEASE_WINDOW_MINUTES = 30
# unwatched episodes a finished season needs before it counts as a binge
BINGE_MIN_BACKLOG = 2
BINGE_NOTIFIED_TIMEOUT = 60 * 60 * 6
BINGE_STATUSES_IGNORED = (Status.DROPPED.value, Status.COMPLETED.value)
AIRING_SOON_LAST_RUN_KEY = "airing_soon_last_run"
AIRING_SOON_INTERVAL_MINUTES = 5


def send_releases():
    """Send notifications for recently released media."""
    now = timezone.now()
    thirty_minutes_ago = now - timezone.timedelta(minutes=30)

    # Get users who should receive notifications
    users = (
        get_user_model()
        .objects.filter(
            ~Q(notification_urls=""),
            release_notifications_enabled=True,
        )
        .prefetch_related("notification_excluded_items")
    )

    if not users.exists():
        return "No users with release notifications enabled"

    # Find events that were released recently and haven't been notified yet
    base_queryset = Event.objects.filter(
        datetime__gte=thirty_minutes_ago,
        datetime__lte=now,
        notification_sent=False,
    ).select_related("item")

    events = Event.objects.sort_with_sentinel_last(base_queryset)

    if not events.exists():
        return "No recent releases found"

    result = send_notifications(
        events=events,
        users=users,
        title="🔔 YamTrack: New Releases Available! 🔔",
    )

    # Mark events as notified
    if result["event_ids"]:
        Event.objects.filter(id__in=result["event_ids"]).update(
            notification_sent=True,
        )
        logger.info("Marked %s events as notified", len(result["event_ids"]))

    return f"{result['event_count']} recent releases processed"


def send_daily_digest():
    """Send daily digest of today's releases to users."""
    # Get current date in the timezone defined in settings
    now_in_current_tz = timezone.localtime()

    # Create start and end of today in the current timezone
    today_start = now_in_current_tz.replace(
        hour=0,
        minute=0,
        second=0,
        microsecond=0,
    )
    today_end = today_start + timezone.timedelta(days=1)

    # Convert back to UTC for database query
    today_start_utc = today_start.astimezone(UTC)
    today_end_utc = today_end.astimezone(UTC)

    # Get users who have enabled daily digest
    users = (
        get_user_model()
        .objects.filter(
            ~Q(notification_urls=""),
            daily_digest_enabled=True,
        )
        .prefetch_related("notification_excluded_items")
    )

    if not users.exists():
        return "No users with daily digest enabled"

    # Get today's events using the converted UTC times
    base_queryset = Event.objects.filter(
        datetime__gte=today_start_utc,
        datetime__lt=today_end_utc,
    ).select_related("item")

    events = Event.objects.sort_with_sentinel_last(base_queryset)

    if not events.exists():
        return "No releases scheduled for today"

    title = "📆 YamTrack: Today's Releases 📆"

    result = send_notifications(
        events=events,
        users=users,
        title=title,
    )

    return f"Daily digest sent for {result['event_count']} releases"


def send_notifications(events, users, title):
    """Process events and send notifications to appropriate users.

    Args:
        events: QuerySet of Event objects
        users: QuerySet of User objects
        title: Notification title

    Returns:
        Dictionary with results information
    """
    event_count = events.count()
    logger.info(
        "Found %s users with this type of notifications enabled",
        users.count(),
    )
    logger.info("Found %s events for notification", event_count)

    # Create event lookup for quick access
    events_by_item_and_content = {}
    event_ids = []

    for event in events:
        key = (event.item.id, event.content_number)
        events_by_item_and_content[key] = event
        event_ids.append(event.id)

    user_releases = get_user_releases(
        users=users,
        target_events=events_by_item_and_content,
    )

    deliver_notifications(user_releases, users, title)

    return {
        "event_count": event_count,
        "event_ids": event_ids,
    }


def get_user_releases(users, target_events):
    """Get user releases with optimized queries that avoid N+1 problems."""
    user_exclusions = {}
    for user in users:
        user_exclusions[user.id] = set(
            user.notification_excluded_items.values_list("id", flat=True),
        )

    user_enabled_types = {}
    for user in users:
        user_enabled_types[user.id] = user.get_active_media_types()

    user_tracking_data = get_all_user_tracking_data(
        users,
        target_events,
        user_exclusions,
    )
    user_releases = {}
    for user in users:
        user_events = []
        enabled_types = user_enabled_types[user.id]
        excluded_items = user_exclusions.get(user.id, set())

        for event in target_events.values():
            # Check if user has excluded this item
            if event.item.media_type != Season and event.item.id in excluded_items:
                continue

            # Check if user is tracking this media type
            if event.item.media_type not in enabled_types:
                continue

            # Check if user is tracking this item
            if is_user_tracking_item(
                user,
                event.item,
                user_tracking_data,
            ):
                user_events.append(event)

        if user_events:
            user_releases[user.id] = user_events

    return user_releases


def get_all_user_tracking_data(users, target_events, user_exclusions):
    """Get all user tracking data for the specified users and events."""
    user_ids = [user.id for user in users]

    # Group items by media type
    items_by_type = {}
    season_items = []
    for event in target_events.values():
        media_type = event.item.media_type

        if media_type == MediaTypes.SEASON.value:
            season_items.append(event.item)
            continue

        if media_type not in items_by_type:
            items_by_type[media_type] = []

        items_by_type[media_type].append(event.item.id)

    # Pre-fetch all tracking data for each media type
    tracking_data = {}

    for media_type, item_ids_for_type in items_by_type.items():
        media_model = apps.get_model(
            app_label="app",
            model_name=media_type.capitalize(),
        )

        # Get all user-item combinations for this media type
        media_objects = media_model.objects.filter(
            user_id__in=user_ids,
            item_id__in=item_ids_for_type,
        ).select_related("item")

        # Store in lookup format: (user_id, item_id) -> media_object
        for media_obj in media_objects:
            key = (media_obj.user_id, media_obj.item_id)
            tracking_data[key] = media_obj

    # Handle TV seasons separately
    tv_tracking_data = get_tv_tracking_data(users, season_items, user_exclusions)
    tracking_data.update(tv_tracking_data)

    return tracking_data


def get_tv_tracking_data(users, season_items, user_exclusions):
    """Get tracking data for TV shows and seasons."""
    user_ids = [user.id for user in users]

    if not season_items:
        return {}

    media_ids = list({item.media_id for item in season_items})

    # Pre-fetch all TV shows and seasons
    tv_lookup, season_lookup = build_tv_lookups(
        user_ids,
        media_ids,
        user_exclusions,
    )

    return determine_season_tracking_status(
        season_items,
        user_ids,
        tv_lookup,
        season_lookup,
    )


def build_tv_lookups(user_ids, media_ids, user_exclusions):
    """Build lookup structures for TV shows and seasons."""
    tv_shows = TV.objects.filter(
        user_id__in=user_ids,
        item__media_id__in=media_ids,
    ).select_related("item")

    seasons = Season.objects.filter(
        user_id__in=user_ids,
        item__media_id__in=media_ids,
    ).select_related("item")

    tv_lookup = {}  # (user_id, media_id) -> TV object
    season_lookup = {}  # (user_id, media_id) -> list of Season objects

    # Build TV lookup
    for tv in tv_shows:
        if tv.item.id not in user_exclusions.get(tv.user.id, set()):
            key = (tv.user_id, tv.item.media_id)
            tv_lookup[key] = tv

    # Build season lookup
    for season in seasons:
        if season.item.id not in user_exclusions.get(season.user.id, set()):
            key = (season.user_id, season.item.media_id)
            if key not in season_lookup:
                season_lookup[key] = []
            season_lookup[key].append(season)

    return tv_lookup, season_lookup


def determine_season_tracking_status(season_items, user_ids, tv_lookup, season_lookup):
    """Determine tracking status for each season item."""
    tracking_data = {}

    for season_item in season_items:
        for user_id in user_ids:
            is_tracking = check_user_season_tracking(
                user_id,
                season_item,
                tv_lookup,
                season_lookup,
            )

            if is_tracking is not None:
                item_key = (user_id, season_item.id)
                tracking_data[item_key] = is_tracking

    return tracking_data


def check_user_season_tracking(user_id, season_item, tv_lookup, season_lookup):
    """Check if a user is tracking a specific season.

    Returns:
        bool: True if tracking, False if not tracking, None if no TV show found
    """
    tv_key = (user_id, season_item.media_id)
    season_key = (user_id, season_item.media_id)

    # Check if user has the TV show and it's active
    tv_show = tv_lookup.get(tv_key)
    if not tv_show or tv_show.status in INACTIVE_TRACKING_STATUSES:
        return None

    # Check for dropped seasons
    user_seasons = season_lookup.get(season_key, [])
    dropped_seasons = [
        s
        for s in user_seasons
        if s.status in INACTIVE_TRACKING_STATUSES
        and s.item.season_number <= season_item.season_number
    ]

    if dropped_seasons:
        first_dropped = min(dropped_seasons, key=lambda s: s.item.season_number)
        return season_item.season_number < first_dropped.item.season_number

    return True


def is_user_tracking_item(user, item, user_tracking_data):
    """Check if user is tracking item using pre-fetched data."""
    media_type = item.media_type

    # Handle TV seasons
    if media_type == MediaTypes.SEASON.value:
        key = (user.id, item.id)
        return user_tracking_data.get(key, False)

    key = (user.id, item.id)
    media_obj = user_tracking_data.get(key)

    if not media_obj:
        return False

    return media_obj.status not in INACTIVE_TRACKING_STATUSES


def deliver_notifications(user_releases, users, title):
    """Deliver notifications to users using calendar logic.

    Args:
        user_releases: Dictionary mapping user IDs to lists of events
        users: QuerySet of User objects
        title: Notification title
    """
    # Create user lookup
    users_by_id = {user.id: user for user in users}

    for user_id, releases in user_releases.items():
        if not releases:
            continue

        user = users_by_id.get(user_id)
        if not user:
            logger.error("User %s not found", user_id)
            continue

        # Get notification URLs for this user
        urls = [
            url.strip() for url in user.notification_urls.splitlines() if url.strip()
        ]
        if not urls:
            continue

        # Format notification
        notification_body = format_notification(releases=releases)

        # Send notification
        send_user_notification(user, urls, title, notification_body)


def format_notification(releases):
    """Format notification text for releases.

    Args:
        releases: List of Event objects to include in the notification

    Returns:
        Formatted notification text as a string
    """
    # Group releases by media type
    releases_by_type = {}
    for event in releases:
        media_type = event.item.media_type
        if media_type not in releases_by_type:
            releases_by_type[media_type] = []
        releases_by_type[media_type].append(event)

    # Format the notification body
    notification_body = []

    notification_body.append("--------------------------------------------")

    # Add releases grouped by media type
    for media_type, media_events in releases_by_type.items():
        icon = app_tags.unicode_icon(media_type)

        # Add a header for each media type with icon
        if media_type == MediaTypes.SEASON.value:
            notification_body.append(f"{icon}  TV Shows")
        else:
            notification_body.append(f"{icon}  {media_type.upper()}")

        for event in media_events:
            if event.is_sentinel_time:
                # Don't show time for sentinel times
                notification_body.append(f"  • {event}")
            else:
                # Convert to local timezone and format
                local_dt = timezone.localtime(event.datetime)
                time_str = local_dt.strftime("%H:%M")
                notification_body.append(f"  • {event} ({time_str})")

        # Add a blank line between media types
        notification_body.append("")

    notification_body.append("Enjoy your media!")

    return "\n".join(notification_body)


def send_user_notification(user, urls, title, body):
    """Send a notification to a specific user.

    Args:
        user: User object
        urls: List of notification URLs
        title: Notification title
        body: Notification body
    """
    apobj = apprise.Apprise()
    for url in urls:
        apobj.add(url)

    try:
        result = apobj.notify(title=title, body=body)

        if result:
            logger.info(
                "Notification sent to %s",
                user.username,
            )
        else:
            logger.error(
                "Failed to send notification to %s",
                user.username,
            )
    except Exception:
        logger.exception("Error sending notification to %s", user.username)


def get_notification_urls(user):
    """Return the Apprise URLs of a user."""
    return [url.strip() for url in user.notification_urls.splitlines() if url.strip()]


def is_season_finale(event):
    """Return whether an event is the last episode of its season.

    The calendar only knows the episodes a provider has announced, so for TV
    the show metadata is asked whether more of the same season is coming.
    """
    if event.content_number is None:
        return False

    later_episodes = Event.objects.filter(
        item=event.item,
        content_number__gt=event.content_number,
    )
    if later_episodes.exists():
        return False

    if event.item.media_type == MediaTypes.SEASON.value:
        try:
            tv_metadata = services.get_media_metadata(
                MediaTypes.TV.value,
                event.item.media_id,
                event.item.source,
            )
        except services.ProviderAPIError:
            return False
        return tv_metadata.get("next_episode_season") != event.item.season_number

    return True


def get_binge_backlog(user, event, excluded_item_ids):
    """Return how many episodes of a finished season a user still has to watch.

    None when the user does not follow it, dropped it or already finished it.
    """
    item = event.item
    if item.id in excluded_item_ids:
        return None

    if item.media_type == MediaTypes.SEASON.value:
        return _season_backlog(user, event, excluded_item_ids)

    anime = Anime.objects.filter(user=user, item=item).order_by("-created_at").first()
    if anime is None or anime.status in BINGE_STATUSES_IGNORED:
        return None
    return event.content_number - anime.progress


def _season_backlog(user, event, excluded_item_ids):
    """Return the episodes a user has left of a season of a show they follow."""
    item = event.item
    tv = (
        TV.objects.filter(
            user=user,
            item__media_id=item.media_id,
            item__source=item.source,
        )
        .select_related("item")
        .first()
    )
    if (
        tv is None
        or tv.status == Status.DROPPED.value
        or tv.item_id in excluded_item_ids
    ):
        return None

    season = Season.objects.filter(user=user, item=item).first()
    if season is None:
        return event.content_number
    if season.status in BINGE_STATUSES_IGNORED:
        return None
    watched = season.episodes.values("item__episode_number").distinct().count()
    return event.content_number - watched


def send_binge_ready():
    """Notify users when a season they have fallen behind on finishes airing."""
    now = timezone.now()
    window_start = now - timezone.timedelta(minutes=RELEASE_WINDOW_MINUTES)

    users = (
        get_user_model()
        .objects.filter(
            ~Q(notification_urls=""),
            binge_notifications_enabled=True,
        )
        .prefetch_related("notification_excluded_items")
    )
    if not users.exists():
        return "No users with binge notifications enabled"

    events = Event.objects.filter(
        datetime__gte=window_start,
        datetime__lte=now,
        content_number__gte=BINGE_MIN_BACKLOG,
        item__media_type__in=(MediaTypes.SEASON.value, MediaTypes.ANIME.value),
    ).select_related("item")

    finales = [
        event
        for event in events
        if is_season_finale(event)
        # only announce a finale once, whatever happens to the release flags
        and cache.add(f"binge_notified_{event.id}", 1, BINGE_NOTIFIED_TIMEOUT)
    ]
    if not finales:
        return "No seasons finished airing"

    sent = 0
    for user in users:
        enabled_types = user.get_active_media_types()
        excluded = set(user.notification_excluded_items.values_list("id", flat=True))
        lines = []
        for event in finales:
            if event.item.media_type not in enabled_types:
                continue
            backlog = get_binge_backlog(user, event, excluded)
            if backlog is None or backlog < BINGE_MIN_BACKLOG:
                continue
            title = event.item.title
            if event.item.media_type == MediaTypes.SEASON.value:
                title += f" S{event.item.season_number}"
            lines.append(
                f"  • {title}: all {event.content_number} episodes are out, "
                f"{backlog} to watch",
            )

        urls = get_notification_urls(user)
        if lines and urls:
            send_user_notification(
                user,
                urls,
                "🍿 YamTrack: Ready to Binge! 🍿",
                "\n".join(lines),
            )
            sent += 1

    return f"{len(finales)} finished seasons processed, {sent} users notified"


def send_airing_soon():
    """Notify users a chosen number of minutes before a release airs.

    Each run covers the releases that entered a user's notice period since
    the previous run, so nothing is announced twice or skipped between runs.
    """
    now = timezone.now()
    interval = timezone.timedelta(minutes=AIRING_SOON_INTERVAL_MINUTES)
    last_run = cache.get(AIRING_SOON_LAST_RUN_KEY) or now - interval
    # after downtime, do not announce what has long since aired
    last_run = max(last_run, now - timezone.timedelta(minutes=RELEASE_WINDOW_MINUTES))
    cache.set(AIRING_SOON_LAST_RUN_KEY, now, None)

    users = (
        get_user_model()
        .objects.filter(
            ~Q(notification_urls=""),
            airing_soon_minutes__gt=0,
        )
        .prefetch_related("notification_excluded_items")
    )
    lead_times = sorted({user.airing_soon_minutes for user in users})
    if not lead_times:
        return "No users with airing soon notifications enabled"

    event_count = 0
    for minutes in lead_times:
        lead = timezone.timedelta(minutes=minutes)
        queryset = Event.objects.filter(
            datetime__gt=last_run + lead,
            datetime__lte=now + lead,
        ).select_related("item")
        # releases without a known time of day cannot be announced in advance
        target_events = {
            (event.item.id, event.content_number): event
            for event in queryset
            if not event.is_sentinel_time
        }
        if not target_events:
            continue

        lead_users = users.filter(airing_soon_minutes=minutes)
        user_releases = get_user_releases(
            users=lead_users,
            target_events=target_events,
        )
        deliver_notifications(
            user_releases,
            lead_users,
            f"⏰ YamTrack: Airing in {minutes} minutes ⏰",
        )
        event_count += len(target_events)

    return f"{event_count} upcoming releases processed"
