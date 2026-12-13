import logging
from datetime import timedelta
from http import HTTPStatus

from celery import shared_task
from django.conf import settings
from django.core.cache import cache
from django.utils import timezone

from app import metadata
from app.models import BookFollow, UserMessage
from app.providers import hardcover, services

logger = logging.getLogger(__name__)


@shared_task(name="Refresh book follows")
def refresh_book_follows():
    """Refresh each public catalog ID once and retain good dates during outages."""
    targets = BookFollow.objects.values_list("kind", "catalog_id").distinct()
    for kind, catalog_id in list(targets):
        try:
            releases = hardcover.upcoming(kind, catalog_id)
        except services.ProviderAPIError as error:
            logger.warning("Could not refresh %s %s: %s", kind, catalog_id, error)
            if error.status_code == HTTPStatus.TOO_MANY_REQUESTS:
                break
            continue
        BookFollow.objects.filter(kind=kind, catalog_id=catalog_id).update(
            upcoming=releases
        )


@shared_task(name="Cleanup user messages")
def cleanup_user_messages():
    """Delete shown user messages older than the configured retention window."""
    cutoff = timezone.now() - timedelta(days=settings.USER_MESSAGE_RETENTION_DAYS)
    deleted_count, _ = UserMessage.objects.filter(
        shown_at__isnull=False,
        shown_at__lt=cutoff,
    ).delete()

    logger.info("Deleted %s old shown user messages.", deleted_count)

    return deleted_count


@shared_task(name="Sync item metadata")
def sync_item_metadata():
    """Store provider metadata on items that do not have it yet.

    Works through one batch per run and queues itself again while items are
    still pending, so a large library is filled in without one long task.
    """
    pending = metadata.pending_items().count()
    remaining = metadata.sync_pending()
    cache.delete(metadata.SYNC_LOCK_KEY)

    # a run that got nowhere (provider down or rate limiting) waits for the
    # next scheduled run instead of retrying in a loop
    if 0 < remaining < pending:
        metadata.queue_sync()

    return remaining
