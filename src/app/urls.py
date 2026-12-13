from django.urls import path, register_converter

from app import (
    converters,
    views,
    views_discovery,
    views_episodes,
    views_folio,
    views_insights,
    views_library,
)

register_converter(converters.MediaTypeChecker, "media_type")
register_converter(converters.SourceChecker, "source")


urlpatterns = [
    path("", views.home, name="home"),
    path("folio/enable", views_folio.enable, name="folio_enable"),
    path(
        "folio/status/<media_type:media_type>/<int:instance_id>",
        views_folio.change,
        name="folio_status",
    ),
    path(
        "folio/watched/<int:show_id>/<int:event_id>",
        views_folio.watched,
        name="folio_watched",
    ),
    path("<str:username>/<media_type:media_type>", views.media_list, name="medialist"),
    path("search", views.media_search, name="search"),
    path("search/suggestions", views_folio.suggestions, name="search_suggestions"),
    path("books/<int:media_id>/author", views.book_author, name="book_author"),
    path("books/<str:kind>/<int:catalog_id>", views.book_catalog, name="book_catalog"),
    path(
        "books/<str:kind>/<int:catalog_id>/follow",
        views.book_follow,
        name="book_follow",
    ),
    path(
        "games/<str:kind>/<int:browse_id>",
        views.game_browse,
        name="game_browse",
    ),
    path(
        "details/<source:source>/<media_type:media_type>/<str:media_id>/<str:title>",
        views.media_details,
        name="media_details",
    ),
    path(
        "details/<source:source>/tv/<str:media_id>/<str:title>/season/<int:season_number>",
        views.season_details,
        name="season_details",
    ),
    path(
        "update-score/<media_type:media_type>/<int:instance_id>",
        views.update_media_score,
        name="update_media_score",
    ),
    path(
        "details/sync/<source:source>/<media_type:media_type>/<str:media_id>",
        views.sync_metadata,
        name="sync_metadata",
    ),
    path(
        "details/sync/<source:source>/<media_type:media_type>/<str:media_id>/<int:season_number>",
        views.sync_metadata,
        name="sync_metadata",
    ),
    path(
        "track_modal/<source:source>/<media_type:media_type>/<str:media_id>",
        views.track_modal,
        name="track_modal",
    ),
    path(
        "track_modal/<source:source>/<media_type:media_type>/<str:media_id>/<int:season_number>",
        views.track_modal,
        name="track_modal",
    ),
    path(
        "progress_edit/<media_type:media_type>/<int:instance_id>",
        views.progress_edit,
        name="progress_edit",
    ),
    path("media_save", views.media_save, name="media_save"),
    path("media_delete", views.media_delete, name="media_delete"),
    path(
        "user_messages/mark_shown",
        views.mark_user_messages_shown,
        name="mark_user_messages_shown",
    ),
    path("episode_save", views.episode_save, name="episode_save"),
    path(
        "history_modal/<source:source>/<media_type:media_type>/<str:media_id>",
        views.history_modal,
        name="history_modal",
    ),
    path(
        "history_modal/<source:source>/<media_type:media_type>/<str:media_id>/<int:season_number>",
        views.history_modal,
        name="history_modal",
    ),
    path(
        "history_modal/<source:source>/<media_type:media_type>/<str:media_id>/<int:season_number>/<int:episode_number>",
        views.history_modal,
        name="history_modal",
    ),
    path(
        "media/history/<str:media_type>/<int:history_id>/delete/",
        views.delete_history_record,
        name="delete_history_record",
    ),
    path("create", views.create_entry, name="create_entry"),
    path("search/parent_tv", views.search_parent_tv, name="search_parent_tv"),
    path(
        "search/parent_season",
        views.search_parent_season,
        name="search_parent_season",
    ),
    path("statistics", views.statistics, name="statistics"),
    path(
        "statistics/items",
        views_insights.statistics_items,
        name="statistics_items",
    ),
    path("wrapup", views_insights.wrapup, name="wrapup"),
    path("wrapup/<int:year>", views_insights.wrapup, name="wrapup"),
    path("wrapup/<int:year>/<int:month>", views_insights.wrapup, name="wrapup"),
    path("discover", views_discovery.discover, name="discover"),
    path(
        "person/<source:source>/<int:person_id>/<str:name>",
        views_discovery.person_details,
        name="person_details",
    ),
    path(
        "ratings/<str:imdb_id>",
        views_discovery.external_ratings,
        name="external_ratings",
    ),
    path(
        "pick/random/<media_type:media_type>",
        views_discovery.random_pick,
        name="random_pick",
    ),
    path("rate", views_library.rate_queue, name="rate_queue"),
    path(
        "library/bulk_edit/<media_type:media_type>",
        views_library.bulk_edit,
        name="bulk_edit",
    ),
    path(
        "saved_views/save/<media_type:media_type>",
        views_library.saved_view_save,
        name="saved_view_save",
    ),
    path(
        "saved_views/delete/<int:view_id>",
        views_library.saved_view_delete,
        name="saved_view_delete",
    ),
    path(
        "episode_review/<int:instance_id>",
        views_episodes.episode_review,
        name="episode_review",
    ),
    path("episode_score", views_episodes.episode_score, name="episode_score"),
    path("episodes_bulk", views_episodes.episodes_bulk, name="episodes_bulk"),
    path("episodes_undo", views_episodes.episodes_undo, name="episodes_undo"),
    path("journal", views.journal, name="journal"),
    path("serviceworker.js", views.service_worker, name="service_worker"),
]
