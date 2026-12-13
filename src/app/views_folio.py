"""Folio search and quick actions. Full entry editing stays in Yamtrack."""

from django.apps import apps
from django.conf import settings
from django.contrib import messages
from django.db import transaction
from django.http import Http404, HttpResponseBadRequest, JsonResponse
from django.shortcuts import get_object_or_404, redirect
from django.template.loader import render_to_string
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET, require_POST
from requests import RequestException

from app import config, discovery, episodes, folio, helpers
from app.models import TV, Book, MediaTypes, ReadingPick, Season, Status
from app.providers import services
from app.templatetags.app_tags import media_url
from app.views_episodes import undo_message
from users.models import User

SUGGESTION_LIMIT = 8


def _suggestion(item):
    """Use summary fields only. Opening a result loads its full details."""
    return {
        "title": item["title"],
        "url": media_url(item),
        "image": item.get("image") or settings.IMG_NONE,
        "type": MediaTypes(item["media_type"]).label,
        "author": item.get("author"),
        "year": item.get("year"),
    }


def _recent(user, kinds):
    """Show recently added titles from this account before typing."""
    entries = []
    for kind in kinds:
        model = apps.get_model("app", kind)
        entries.extend(
            model.objects.filter(user=user)
            .select_related("item")
            .order_by("-created_at", "-pk")[:SUGGESTION_LIMIT]
        )
    latest = sorted(entries, key=lambda entry: entry.created_at, reverse=True)
    unique = {}
    for entry in latest:
        item = entry.item
        if item.pk in unique:
            continue
        unique[item.pk] = {
            "title": item.title,
            "url": media_url(item),
            "image": item.image or settings.IMG_NONE,
            "type": MediaTypes(item.media_type).label,
            "year": item.release_date.year if item.release_date else None,
        }
        if len(unique) == SUGGESTION_LIMIT:
            break
    return list(unique.values())


def _suggest_all(user, query):
    """Prioritize exact matches, then interleave each provider's best hits."""
    ranked = []
    failed = False
    for _, (data, error) in discovery.search_providers(user, query):
        if error:
            failed = True
            continue
        for rank, item in enumerate(data["results"][:SUGGESTION_LIMIT]):
            exact = item["title"].casefold() == query.casefold()
            ranked.append((not exact, rank, item))
    ranked.sort(key=lambda match: match[:2])
    items = [_suggestion(item) for _, _, item in ranked[:SUGGESTION_LIMIT]]
    return JsonResponse({"results": items, "partial": failed})


@require_GET
@never_cache
def suggestions(request):
    """Search enabled sources without updating the last submitted search type."""
    query = request.GET.get("q", "").strip()
    kind = request.GET.get("media_type", "all")
    source = request.GET.get("source")
    enabled = set(request.user.get_enabled_media_types()) - {MediaTypes.SEASON}
    if kind != "all" and kind not in enabled:
        raise Http404
    if source and (kind == "all" or source not in config.get_sources(kind)):
        return HttpResponseBadRequest("Invalid search source")
    if not query:
        recent = _recent(request.user, enabled if kind == "all" else [kind])
        return JsonResponse({"results": recent})
    if kind == "all":
        return _suggest_all(request.user, query)
    source = source or config.get_default_source_name(kind).value
    try:
        data = services.search(kind, query, 1, source)
    except (services.ProviderAPIError, RequestException):
        return JsonResponse({"results": [], "partial": True})
    return JsonResponse(
        {"results": [_suggestion(item) for item in data["results"][:SUGGESTION_LIMIT]]}
    )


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
        if isinstance(entry, Book) and value == Status.COMPLETED:
            # Offer the first handpicked book without starting it on the user's behalf.
            user = request.user
            following = None if folio.current_book(user) else folio.picks(user).first()
            messages.success(
                request,
                render_to_string(
                    "app/folio/finished.html",
                    {"book": entry, "following": following},
                    request=request,
                ),
            )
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
