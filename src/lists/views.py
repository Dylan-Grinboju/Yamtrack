import logging

from django.contrib import messages
from django.core.paginator import Paginator
from django.db import transaction
from django.db.models import Count, F, OuterRef, Q, Subquery
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.utils.html import format_html
from django.views.decorators.http import require_GET, require_POST

from app import config, helpers
from app.models import Item, MediaManager, MediaTypes
from app.providers import services
from lists.forms import CustomListForm
from lists.models import CustomList, CustomListItem
from users.models import ListDetailSortChoices, ListSortChoices, MediaStatusChoices

logger = logging.getLogger(__name__)
MAX_ID_DIGITS = 18


@require_GET
def lists(request):
    """Return the custom list page."""
    # Get parameters from request
    search_query = request.GET.get("q", "")
    page = request.GET.get("page", 1)
    sort_by = request.user.update_preference("lists_sort", request.GET.get("sort"))

    custom_lists = CustomList.objects.get_user_lists(request.user)

    if search_query:
        custom_lists = custom_lists.filter(
            Q(name__icontains=search_query) | Q(description__icontains=search_query),
        )

    if sort_by == "name":
        custom_lists = custom_lists.order_by("name")
    elif sort_by == "items_count":
        custom_lists = custom_lists.annotate(
            items_count=Count("items", distinct=True),
        ).order_by("-items_count")
    elif sort_by == "newest_first":
        custom_lists = custom_lists.order_by("-id")
    else:  # last_item_added is the default
        # Get the latest update date for each list
        custom_lists = custom_lists.annotate(
            latest_update=Subquery(
                CustomListItem.objects.filter(
                    custom_list=OuterRef("pk"),
                )
                .order_by("-date_added")
                .values("date_added")[:1],
            ),
        ).order_by("-latest_update", "name")

    items_per_page = 20
    paginator = Paginator(custom_lists, items_per_page)
    lists_page = paginator.get_page(page)

    # Create a form for each list
    # needs unique id for django-select2
    for i, custom_list in enumerate(lists_page, start=1):
        custom_list.form = CustomListForm(
            instance=custom_list,
            auto_id=f"id_{i}_%s",
        )

    if request.headers.get("HX-Request"):
        return render(
            request,
            "lists/components/list_grid.html",
            {
                "custom_lists": lists_page,
            },
        )

    create_list_form = CustomListForm()

    return render(
        request,
        "lists/custom_lists.html",
        {
            "custom_lists": lists_page,
            "form": create_list_form,
            "current_sort": sort_by,
            "sort_choices": ListSortChoices.choices,
        },
    )


@require_GET
def list_detail(request, list_id):
    """Return the detail page of a custom list."""
    custom_list = get_object_or_404(
        CustomList.objects.select_related("owner").prefetch_related("collaborators"),
        id=list_id,
    )

    if not custom_list.user_can_view(request.user):
        msg = "List not found"
        raise Http404(msg)

    # Get and process request parameters
    params = {
        "sort_by": request.user.update_preference(
            "list_detail_sort",
            request.GET.get("sort"),
        ),
        "media_type": request.GET.get("type", "all"),
        "status_filter": request.user.update_preference(
            "list_detail_status",
            request.GET.get("status"),
        ),
        "page": int(request.GET.get("page", 1)),
        "search_query": request.GET.get("q", ""),
    }

    # Build and filter base queryset
    items = custom_list.items.all()
    if params["search_query"]:
        items = items.filter(title__icontains=params["search_query"])
    if params["media_type"] != "all":
        items = items.filter(media_type=params["media_type"])

    # Get distinct media types for filtering
    media_types = items.values_list("media_type", flat=True).distinct()
    media_manager = MediaManager()
    media_by_item_id = {}

    # Filter by status if specified
    if params["status_filter"] != MediaStatusChoices.ALL:
        item_ids = items.values_list("id", flat=True)
        media_by_item_id = media_manager.fetch_media_for_items(
            media_types,
            item_ids,
            request.user,
            status_filter=params["status_filter"],
        )
        # Filter items to only those with the specified status
        items = items.filter(id__in=media_by_item_id.keys())

    # Apply sorting
    sort_mapping = {
        "date_added": ["-customlistitem__date_added"],
        "title": [
            F("title").asc(nulls_last=True),
            F("season_number").asc(nulls_first=True),
            F("episode_number").asc(nulls_first=True),
        ],
        "media_type": ["media_type"],
    }
    items = items.order_by(
        *sort_mapping.get(params["sort_by"], ["-customlistitem__date_added"]),
    )

    # Paginate
    paginator = Paginator(items, 16)
    items_page = paginator.get_page(params["page"])

    # If no status filter was applied, fetch media objects for paginated items only
    if params["status_filter"] == MediaStatusChoices.ALL:
        media_types_in_page = {item.media_type for item in items_page}
        page_item_ids = [item.id for item in items_page]
        media_by_item_id = media_manager.fetch_media_for_items(
            media_types_in_page,
            page_item_ids,
            request.user,
        )

    # Annotate items with media objects
    for item in items_page:
        item.media = media_by_item_id.get(item.id)

    # Base context for both full and partial responses
    context = {
        "custom_list": custom_list,
        "items": items_page,
        "has_next": items_page.has_next(),
        "next_page_number": items_page.next_page_number()
        if items_page.has_next()
        else None,
        "current_sort": params["sort_by"],
        "current_status": params["status_filter"] or MediaStatusChoices.ALL,
        "sort_choices": ListDetailSortChoices.choices,
        "status_choices": MediaStatusChoices.choices,
    }

    # Additional context for full page render. Soft-navigation body swaps (e.g.
    # after saving from an edit modal) also need the full page, not the partial.
    if not request.headers.get("HX-Request") or request.headers.get(
        "X-Soft-Navigation"
    ):
        context.update(
            {
                "form": CustomListForm(instance=custom_list),
                "media_types": MediaTypes.values,
                "items_count": paginator.count,
                "collaborators_count": custom_list.collaborators.count() + 1,
                "can_add_items": custom_list.user_can_edit(request.user),
                "add_media_type": default_add_media_type(custom_list, request.user),
                "add_media_types": _searchable_media_types(request.user),
            },
        )
        return render(request, "lists/list_detail.html", context)

    # HTMX partial response
    return render(request, "lists/components/media_grid.html", context)


@require_POST
def create(request):
    """Create a new custom list."""
    form = CustomListForm(request.POST)
    if form.is_valid():
        custom_list = form.save(commit=False)
        custom_list.owner = request.user
        custom_list.save()
        form.save_m2m()
        logger.info("%s list created successfully.", custom_list)
    else:
        logger.error(form.errors.as_json())
        helpers.form_error_messages(form, request)
    return helpers.redirect_back(request)


@require_POST
def edit(request):
    """Edit an existing custom list."""
    list_id = request.POST.get("list_id")
    custom_list = get_object_or_404(CustomList, id=list_id)
    if custom_list.user_can_edit(request.user):
        form = CustomListForm(request.POST, instance=custom_list)
        if form.is_valid():
            form.save()
            logger.info("%s list edited successfully.", custom_list)
    else:
        messages.error(request, "You do not have permission to edit this list.")
    return helpers.redirect_back(request)


@require_POST
def delete(request):
    """Delete a custom list."""
    list_id = request.POST.get("list_id")
    custom_list = get_object_or_404(CustomList, id=list_id)
    if custom_list.user_can_delete(request.user):
        custom_list.delete()
        logger.info("%s list deleted successfully.", custom_list)
        return redirect("lists")

    messages.error(request, "You do not have permission to delete this list.")
    return helpers.redirect_back(request)


def _get_or_create_item(
    source,
    media_type,
    media_id,
    season_number=None,
    episode_number=None,
):
    """Return the Item for a provider entry, creating it from metadata if needed."""
    try:
        return Item.objects.get(
            media_id=media_id,
            source=source,
            media_type=media_type,
            season_number=season_number,
            episode_number=episode_number,
        )
    except Item.DoesNotExist:
        metadata = services.get_media_metadata(
            media_type,
            media_id,
            source,
            [season_number],
            episode_number,
        )
        return Item.objects.create(
            media_id=media_id,
            source=source,
            media_type=media_type,
            season_number=season_number,
            episode_number=episode_number,
            title=metadata["title"],
            image=metadata["image"],
        )


def _get_editable_list(user, list_id):
    """Return a list the user owns or collaborates on, or 404."""
    return get_object_or_404(
        CustomList.objects.filter(
            Q(owner=user) | Q(collaborators=user),
            id=list_id,
        ).distinct(),
    )


def _searchable_media_types(user):
    """Return the media types the add-items search can query."""
    return [
        media_type
        for media_type in user.get_enabled_media_types()
        if media_type != MediaTypes.SEASON.value
    ]


def default_add_media_type(custom_list, user):
    """Pick the add-items search type: what the list mostly holds, else last used."""
    searchable = _searchable_media_types(user)
    counts = (
        custom_list.items.filter(media_type__in=searchable)
        .values("media_type")
        .annotate(total=Count("id"))
        .order_by("-total")
    )
    if counts:
        return counts[0]["media_type"]
    if user.last_search_type in searchable:
        return user.last_search_type
    return searchable[0] if searchable else MediaTypes.TV.value


@require_GET
def list_add_search(request, list_id):
    """Search a provider and return results that can be added to this list."""
    custom_list = _get_editable_list(request.user, list_id)
    searchable = _searchable_media_types(request.user)
    media_type = request.GET.get("media_type")
    if media_type not in searchable:
        media_type = default_add_media_type(custom_list, request.user)
    query = request.GET.get("q", "").strip()
    try:
        page = max(int(request.GET.get("page", 1)), 1)
    except ValueError:
        page = 1

    results = []
    has_next = False
    if query:
        source = config.get_default_source_name(media_type).value
        data = services.search(media_type, query, page, source)
        results = data.get("results", [])
        has_next = page < data.get("total_pages", 1)

        in_list = set(
            custom_list.items.filter(
                media_type=media_type,
                source=source,
                season_number=None,
                episode_number=None,
            ).values_list("media_id", flat=True),
        )
        for result in results:
            result["in_list"] = str(result["media_id"]) in in_list

    return render(
        request,
        "lists/components/add_items_results.html",
        {
            "custom_list": custom_list,
            "results": results,
            "query": query,
            "media_type": media_type,
            "page": page,
            "has_next": has_next,
        },
    )


@require_POST
def list_add_toggle(request, list_id):
    """Add a search result to this list, or remove it if it is already there."""
    custom_list = _get_editable_list(request.user, list_id)
    media_type = request.POST["media_type"]
    if media_type not in _searchable_media_types(request.user):
        msg = "Unsupported media type"
        raise Http404(msg)
    item = _get_or_create_item(
        request.POST["source"],
        media_type,
        request.POST["media_id"],
    )

    if custom_list.items.filter(id=item.id).exists():
        custom_list.items.remove(item)
        logger.info("%s removed from %s.", item, custom_list)
        in_list = False
    else:
        custom_list.items.add(item)
        logger.info("%s added to %s.", item, custom_list)
        in_list = True

    response = render(
        request,
        "lists/components/add_item_button.html",
        {
            "custom_list": custom_list,
            "result": {
                "media_id": item.media_id,
                "source": item.source,
                "media_type": item.media_type,
                "title": item.title,
                "in_list": in_list,
            },
            "items_count": custom_list.items.count(),
            "oob_count": True,
        },
    )
    response["HX-Trigger"] = "list-items-changed"
    return response


@require_GET
def lists_modal(
    request,
    source,
    media_type,
    media_id,
    season_number=None,
    episode_number=None,
):
    """Return the modal showing all custom lists and allowing to add to them."""
    item = _get_or_create_item(
        source,
        media_type,
        media_id,
        season_number,
        episode_number,
    )

    custom_lists = CustomList.objects.get_user_lists_with_item(request.user, item)
    if request.GET.get("folio"):
        return render(
            request,
            "app/folio/membership.html",
            {"item": item, "custom_lists": custom_lists},
        )

    return render(
        request,
        "lists/components/fill_lists.html",
        {"item": item, "custom_lists": custom_lists},
    )


@require_POST
@transaction.atomic
def memberships(request, item_id):
    """Apply only changed memberships in lists this user can still edit."""
    item = get_object_or_404(Item, pk=item_id)
    initial = set(request.POST.getlist("initial"))
    selected = set(request.POST.getlist("selected"))
    changes = initial ^ selected
    editable = CustomList.objects.filter(
        Q(owner=request.user) | Q(collaborators=request.user),
        pk__in=[
            int(pk) for pk in changes if pk.isdecimal() and len(pk) <= MAX_ID_DIGITS
        ],
    ).distinct()
    destination = None
    for group in editable:
        if str(group.pk) in selected:
            group.items.add(item)
            destination = group.pk
        else:
            group.items.remove(item)
    name = request.POST.get("new_list", "").strip()
    if name:
        new = CustomList.objects.create(owner=request.user, name=name[:255])
        new.items.add(item)
        destination = new.pk
    messages.success(
        request,
        format_html(
            '<span data-saved-item="{}" data-saved-list="{}">'
            "Updated lists for {}.</span>",
            item.pk,
            destination or "",
            item.title,
        ),
    )
    return helpers.redirect_back(request)


@require_POST
def list_item_toggle(request):
    """Add or remove an item from a custom list."""
    item_id = request.POST["item_id"]
    custom_list_id = request.POST["custom_list_id"]

    item = get_object_or_404(Item, id=item_id)
    custom_list = get_object_or_404(
        CustomList.objects.filter(
            Q(owner=request.user) | Q(collaborators=request.user),
            id=custom_list_id,
        ).distinct(),  # To prevent duplicates, when user is owner and collaborator
    )

    if custom_list.items.filter(id=item.id).exists():
        custom_list.items.remove(item)
        logger.info("%s removed from %s.", item, custom_list)
        has_item = False
    else:
        custom_list.items.add(item)
        logger.info("%s added to %s.", item, custom_list)
        has_item = True

    return render(
        request,
        "lists/components/list_item_button.html",
        {"custom_list": custom_list, "item": item, "has_item": has_item},
    )
