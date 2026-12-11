"""Views for the statistics drill-down and the wrap-ups."""

import logging

from django.http import Http404
from django.shortcuts import render
from django.utils import timezone
from django.views.decorators.http import require_GET

from app import insights
from app import statistics as stats

logger = logging.getLogger(__name__)

FIRST_YEAR = 1900
MONTHS_IN_YEAR = 12
MAX_ITEMS = 300


@require_GET
def statistics_items(request):
    """List the titles behind a segment of a statistics chart."""
    start_date, end_date = stats.parse_activity_date_range(request)
    user_media, _ = stats.get_user_media(request.user, start_date, end_date)
    entries, description = insights.filter_entries(
        insights.collect_entries(
            user_media,
            include_seasons=insights.includes_seasons(request.GET),
        ),
        request.GET,
    )

    context = {
        "entries": entries[:MAX_ITEMS],
        "total": len(entries),
        "description": description,
        "start_date": start_date,
        "end_date": end_date,
        "range_query": stats.get_range_query(request),
    }
    return render(request, "app/statistics_items.html", context)


@require_GET
def wrapup(request, year=None, month=None):
    """Show the wrap-up of a year or of a month."""
    today = timezone.localdate()
    if year is None:
        year = today.year
    if not FIRST_YEAR <= year <= today.year + 1 or (
        month is not None and not 1 <= month <= MONTHS_IN_YEAR
    ):
        raise Http404

    data = insights.get_wrapup(request.user, year, month)
    context = {
        "wrapup": data,
        "share": insights.get_share_data(data),
        "periods": insights.get_wrapup_periods(request.user, year),
    }
    return render(request, "app/wrapup.html", context)
