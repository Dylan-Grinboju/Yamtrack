"""Small tracker actions for Folio. Full entry editing stays in Yamtrack."""

from django.contrib import messages
from django.db import transaction
from django.http import Http404, HttpResponseBadRequest
from django.shortcuts import get_object_or_404, redirect
from django.utils import timezone
from django.views.decorators.http import require_POST

from app import episodes, folio, helpers
from app.models import TV, Book, ReadingPick, Season, Status
from app.views_episodes import undo_message
from users.models import User


@require_POST
def enable(request):
    """Opt in without changing any of the user's library preferences."""
    request.user.theme = "folio"
    request.user.save(update_fields=["theme"])
    return redirect("home")


def _book_change(request, book, value):
    """Check capacity and require explicit confirmation before pausing a book."""
    shelf = folio.reading_shelf(request.user)
    current = shelf["current_book"]
    if value == folio.NEXT:
        if book.status != Status.PLANNING:
            messages.error(request, "Only books from your backlog can be shortlisted.")
        elif shelf["available"]:
            ReadingPick.objects.get_or_create(book=book)
        elif book not in shelf["queue"]:
            messages.error(request, "Your reading list is full. Remove a pick first.")
        return False
    if value == Status.PLANNING:
        ReadingPick.objects.filter(book=book).delete()
    if value != Status.IN_PROGRESS:
        return True
    if current and current != book:
        if request.POST.get("replace") != str(current.pk):
            messages.warning(
                request, "Your current book changed. Choose again in Books."
            )
            return False
        current.status = Status.PAUSED
        current.save()
    elif not current and book not in shelf["queue"] and not shelf["available"]:
        messages.error(
            request, "Remove a pick or start one of the five selected books."
        )
        return False
    return True


@require_POST
@transaction.atomic
def change(request, media_type, instance_id):
    """Change a single owned entry through its model to retain tracking history."""
    if media_type not in folio.TABS:
        raise Http404
    value = request.POST.get("status")
    if value not in Status.values and not (
        media_type == "book" and value == folio.NEXT
    ):
        return HttpResponseBadRequest("Invalid status")
    if media_type == "book":
        User.objects.select_for_update().get(pk=request.user.pk)
    entry = helpers.get_owned_media_or_404(request, media_type, instance_id)
    if isinstance(entry, Book) and not _book_change(request, entry, value):
        return helpers.redirect_back(request)
    if value != entry.status:
        if media_type != "tv":
            now = timezone.now().replace(second=0, microsecond=0)
            if value == Status.IN_PROGRESS and entry.start_date is None:
                entry.start_date = now
            if value == Status.COMPLETED and entry.end_date is None:
                entry.end_date = now
        entry.status = value
        entry.save()
    return helpers.redirect_back(request)


@require_POST
@transaction.atomic
def watched(request, show_id, event_id):
    """Record exactly the aired episode displayed, even after a stale double tap."""
    show = get_object_or_404(
        TV.objects.select_for_update().select_related("item"),
        user=request.user,
        pk=show_id,
    )
    show.next_up = show.upcoming = None
    if show.status in folio.ACTIVE:
        folio.upcoming_episodes(request.user, [show])
    event = show.next_up
    if not event or event.pk != event_id:
        messages.info(request, "Up next has changed. Your watch history is unchanged.")
        return helpers.redirect_back(request)
    season, _ = Season.objects.get_or_create(
        user=request.user,
        item=event.item,
        related_tv=show,
        defaults={"status": Status.IN_PROGRESS},
    )
    end = request.user.resolve_watch_date(
        timezone.now().replace(second=0, microsecond=0),
        episodes.to_datetime(event.datetime),
    )
    created = season.watch(event.content_number, end)
    undo_message(request, f"Watched {event.code}", [created])
    return helpers.redirect_back(request)
