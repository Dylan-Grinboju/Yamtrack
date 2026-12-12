"""Views for the episodes of a season."""

import logging

from django.contrib import messages
from django.http import HttpResponseBadRequest, JsonResponse
from django.template.loader import render_to_string
from django.utils.safestring import mark_safe
from django.views.decorators.http import require_POST

from app import episodes, helpers
from app.models import Episode, Season

logger = logging.getLogger(__name__)

MAX_SCORE = 10


def count_episodes(count):
    """Return "1 episode" or "3 episodes"."""
    return f"{count} episode{'' if count == 1 else 's'}"


def undo_message(request, text, created):
    """Queue a toast describing an episode change, with an Undo button."""
    if not created:
        return
    html = render_to_string(
        "app/components/messages/undo_episodes.html",
        {"text": text, "episode_ids": [episode.id for episode in created]},
        request=request,
    )
    # the template escapes the text, the markup itself is ours
    messages.success(request, mark_safe(html))  # noqa: S308


def _get_season(request):
    """Return the user's season named in the POST data, or None."""
    return Season.objects.filter(
        item__media_id=request.POST.get("media_id"),
        item__source=request.POST.get("source"),
        item__season_number=request.POST.get("season_number"),
        item__episode_number=None,
        user=request.user,
    ).first()


@require_POST
def episode_review(request, instance_id):
    """Edit one watch without adding another or changing its date."""
    episode = helpers.get_owned_media_or_404(request, "episode", instance_id)
    if "review" not in request.POST:
        return HttpResponseBadRequest("Missing review")
    review = request.POST["review"].strip()
    if episode.review != review:
        episode.review = review
        episode.save(update_fields={"review"})
    return helpers.redirect_back(request)


@require_POST
def episode_score(request):
    """Rate an episode the user has watched or skipped."""
    season = _get_season(request)
    try:
        episode_number = int(request.POST["episode_number"])
        raw_score = request.POST.get("score", "").strip()
        score = float(raw_score) if raw_score else None
    except (KeyError, ValueError):
        return HttpResponseBadRequest("Invalid data")

    if score is not None and not 0 <= score <= MAX_SCORE:
        return HttpResponseBadRequest("Invalid score")

    if season is None or not episodes.set_score(season, episode_number, score):
        return HttpResponseBadRequest("Watch the episode before rating it")

    return JsonResponse({"success": True, "score": score})


@require_POST
def episodes_bulk(request):
    """Watch, unwatch or skip several episodes of a season at once."""
    action = request.POST.get("action")
    date_mode = request.POST.get("date_mode", "now")
    try:
        numbers = sorted(
            {int(number) for number in request.POST.getlist("episode_numbers")},
        )
        season_number = int(request.POST["season_number"])
    except (KeyError, ValueError):
        return HttpResponseBadRequest("Invalid data")

    if (
        not numbers
        or action not in episodes.BULK_ACTIONS
        or date_mode not in episodes.DATE_MODES
    ):
        return HttpResponseBadRequest("Nothing selected or unknown action")

    if action == "unwatch":
        season = _get_season(request)
        count = episodes.unwatch_many(season, numbers) if season else 0
        messages.success(request, f"Removed the entries of {count_episodes(count)}.")
        return helpers.redirect_back(request)

    season = episodes.get_or_create_season(
        request.user,
        request.POST["media_id"],
        request.POST["source"],
        season_number,
    )

    if action == "skip":
        # The single-episode tracking dialog also submits its review on Skip.
        review = request.POST.get("review", "").strip() if len(numbers) == 1 else ""
        created = episodes.skip_many(season, numbers, review=review)
        undo_message(request, f"Skipped {count_episodes(len(created))}", created)
    else:
        season_metadata = episodes.get_season_metadata(season)
        selected = [
            episode
            for episode in season_metadata["episodes"]
            if episode["episode_number"] in numbers
        ]
        dates = episodes.resolve_dates(
            selected,
            date_mode,
            custom=request.POST.get("date"),
            start=request.POST.get("date_start"),
            end=request.POST.get("date_end"),
        )
        created = episodes.watch_many(
            season,
            [episode["episode_number"] for episode in selected],
            dates,
        )
        undo_message(request, f"Watched {count_episodes(len(created))}", created)

    if not created:
        messages.info(request, "Those episodes already have an entry.")

    return helpers.redirect_back(request)


@require_POST
def episodes_undo(request):
    """Remove episode entries that were just created."""
    episode_ids = [
        int(episode_id)
        for episode_id in request.POST.getlist("episode_ids")
        if episode_id.isdigit()
    ]
    entries = Episode.objects.filter(
        id__in=episode_ids,
        related_season__user=request.user,
    ).order_by("-item__episode_number")
    count = 0
    for episode in entries:
        episode.delete()
        count += 1

    messages.info(request, f"Undone, removed {count} episode entries.")
    return helpers.redirect_back(request)
