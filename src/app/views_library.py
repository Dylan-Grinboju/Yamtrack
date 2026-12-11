"""Views for working on a whole media list: bulk edits, saved views, rating."""

import logging
from urllib.parse import urlencode

from django.contrib import messages
from django.http import HttpResponseBadRequest
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.views.decorators.http import require_GET, require_POST

from app import helpers, library
from app.models import MediaTypes, SavedView, Status
from app.templatetags import app_tags

logger = logging.getLogger(__name__)

MAX_SCORE = 10
RATE_QUEUE_SIZE = 60


@require_POST
def bulk_edit(request, media_type):
    """Change the status or score of several entries, or delete them."""
    instance_ids = [
        int(instance_id)
        for instance_id in request.POST.getlist("instance_ids")
        if instance_id.isdigit()
    ]
    action = request.POST.get("action")
    if not instance_ids or action not in library.BULK_ACTIONS:
        return HttpResponseBadRequest("Nothing selected or unknown action")

    try:
        value = library.parse_bulk_value(action, request.POST)
    except ValueError:
        return HttpResponseBadRequest("Invalid status or score")

    count = library.bulk_update(request.user, media_type, instance_ids, action, value)

    label = app_tags.media_type_readable_plural(media_type).lower()
    if action == "delete":
        msg = f"Deleted {count} {label}."
    elif action == "status":
        msg = f"Marked {count} {label} as {Status(value).label}."
    elif value is None:
        msg = f"Cleared the score of {count} {label}."
    else:
        msg = f"Scored {count} {label} {value:g}."
    messages.success(request, msg)

    return helpers.redirect_back(request)


@require_POST
def saved_view_save(request, media_type):
    """Save the current filters and sort of a media list under a name."""
    name = request.POST.get("name", "").strip()[:50]
    if not name:
        messages.error(request, "Give the view a name.")
        return helpers.redirect_back(request)

    params = {
        key: request.POST[key] for key in library.VIEW_PARAMS if request.POST.get(key)
    }
    SavedView.objects.update_or_create(
        user=request.user,
        media_type=media_type,
        name=name,
        defaults={"params": params},
    )
    messages.success(request, f'Saved the view "{name}".')

    url = reverse("medialist", args=[request.user.username, media_type])
    return redirect(f"{url}?{urlencode(params)}")


@require_POST
def saved_view_delete(request, view_id):
    """Delete a saved view."""
    view = get_object_or_404(SavedView, id=view_id, user=request.user)
    view.delete()
    messages.success(request, f'Deleted the view "{view.name}".')
    return helpers.redirect_back(request)


@require_GET
def rate_queue(request):
    """List finished media that was never scored, to rate it in one go."""
    media_types = [
        media_type
        for media_type in request.user.get_enabled_media_types()
        if media_type != MediaTypes.SEASON.value
    ]
    selected = request.GET.get("type")
    if selected in media_types:
        queue_types = [selected]
    else:
        selected = ""
        queue_types = media_types

    entries = library.get_unrated(request.user, queue_types)

    context = {
        "entries": entries[:RATE_QUEUE_SIZE],
        "total": len(entries),
        "media_types": media_types,
        "selected_type": selected,
    }
    return render(request, "app/rate_queue.html", context)
