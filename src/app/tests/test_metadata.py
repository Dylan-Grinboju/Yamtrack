from datetime import date, timedelta
from functools import partial
from unittest.mock import MagicMock, patch

import requests
from django.test import TestCase
from django.utils import timezone

from app import metadata, tasks
from app.models import Item, MediaTypes, Sources
from app.providers import services
from app.tests import fakes

MOVIE_METADATA = {
    "title": "The Matrix",
    "genres": ["Action", {"name": "Science Fiction"}, "Action"],
    "runtime_minutes": 136,
    "details": {
        "release_date": "1999-03-31",
        "country": "United States",
        "studios": ["Village Roadshow Pictures", "Silver Pictures"],
    },
    "cast": [
        {"id": 6384, "name": "Keanu Reeves", "character": "Neo"},
        {"id": 2975, "name": "Laurence Fishburne", "character": "Morpheus"},
    ],
    "crew": [
        {"id": 9340, "name": "Lana Wachowski", "jobs": ["Director", "Writer"]},
        {"id": 1, "name": "Don Davis", "jobs": ["Composer"]},
    ],
}


def provider_error(status_code):
    """Return a ProviderAPIError carrying an HTTP status."""
    response = MagicMock(status_code=status_code, text="error")
    return services.ProviderAPIError(
        Sources.TMDB.value,
        requests.exceptions.HTTPError(response=response),
    )


class ParseTests(TestCase):
    """Test the loose date and duration parsers."""

    def test_parse_release_date(self):
        """Dates come as full dates, partial dates, years and free text."""
        cases = {
            "1999-03-31": date(1999, 3, 31),
            "1999-03": date(1999, 3, 1),
            "1999": date(1999, 1, 1),
            1999: date(1999, 1, 1),
            "Spring 2001": date(2001, 1, 1),
            "2001-02-31": date(2001, 1, 1),
            "": None,
            None: None,
            "unknown": None,
        }
        for value, expected in cases.items():
            with self.subTest(value=value):
                self.assertEqual(metadata.parse_release_date(value), expected)

        today = timezone.localdate()
        self.assertEqual(metadata.parse_release_date(today), today)

    def test_parse_duration(self):
        """Durations come as minutes or readable text."""
        cases = {
            "1h 30m": 90,
            "2h": 120,
            "24 min": 24,
            "45m": 45,
            90: 90,
            0: None,
            "": None,
            "unknown": None,
        }
        for value, expected in cases.items():
            with self.subTest(value=value):
                self.assertEqual(metadata.parse_duration(value), expected)


class ExtractTests(TestCase):
    """Test turning provider metadata into Item field values."""

    def test_extract_movie(self):
        """A movie keeps its genres, date, runtime, studios, cast and director."""
        values = metadata.extract(MediaTypes.MOVIE.value, MOVIE_METADATA)

        self.assertEqual(values["genres"], ["Action", "Science Fiction"])
        self.assertEqual(values["release_date"], date(1999, 3, 31))
        self.assertEqual(values["runtime_minutes"], 136)
        self.assertEqual(values["country"], "United States")
        self.assertEqual(
            values["studios"],
            ["Village Roadshow Pictures", "Silver Pictures"],
        )
        self.assertEqual(
            values["people"],
            [
                {"name": "Keanu Reeves", "role": "actor", "id": 6384},
                {"name": "Laurence Fishburne", "role": "actor", "id": 2975},
                {"name": "Lana Wachowski", "role": "director", "id": 9340},
            ],
        )

    def test_extract_game_uses_developers(self):
        """Games credit their developers and have no runtime."""
        values = metadata.extract(
            MediaTypes.GAME.value,
            {
                "genres": ["Adventure"],
                "details": {
                    "release_date": "2015-05-19",
                    "developers": ["CD Projekt RED"],
                    "publishers": ["WB Games"],
                },
            },
        )

        self.assertEqual(values["studios"], ["CD Projekt RED"])
        self.assertIsNone(values["runtime_minutes"])
        self.assertEqual(values["people"], [])

    def test_extract_book_authors_and_readable_runtime(self):
        """Authors are remembered and a text runtime is parsed."""
        values = metadata.extract(
            MediaTypes.BOOK.value,
            {
                "details": {
                    "publish_date": "1965",
                    "author": ["Frank Herbert"],
                    "publishers": ["Chilton Books"],
                    "runtime": "1h 5m",
                },
            },
        )

        self.assertEqual(values["release_date"], date(1965, 1, 1))
        self.assertEqual(values["studios"], ["Chilton Books"])
        self.assertEqual(
            values["people"], [{"name": "Frank Herbert", "role": "author"}]
        )
        self.assertEqual(values["runtime_minutes"], 65)

    def test_extract_empty_metadata(self):
        """Missing metadata gives empty values, not errors."""
        values = metadata.extract(MediaTypes.MOVIE.value, {})

        self.assertEqual(values["genres"], [])
        self.assertIsNone(values["release_date"])
        self.assertEqual(values["country"], "")


class SyncTests(TestCase):
    """Test storing metadata on items and the background sync."""

    def setUp(self):
        """Create a movie item that was never synced."""
        self.item = fakes.make_item(MediaTypes.MOVIE.value, "603")

    def test_needs_sync(self):
        """Unsynced and stale items need a sync, manual ones never do."""
        self.assertTrue(metadata.needs_sync(self.item))

        self.item.metadata_synced_at = timezone.now()
        self.assertFalse(metadata.needs_sync(self.item))

        self.item.metadata_synced_at = timezone.now() - timedelta(days=31)
        self.assertTrue(metadata.needs_sync(self.item))

        manual = Item(source=Sources.MANUAL.value)
        self.assertFalse(metadata.needs_sync(manual))

    def test_apply_stores_and_stamps(self):
        """Applying metadata saves the fields and the sync time."""
        metadata.apply(self.item, MOVIE_METADATA)

        self.item.refresh_from_db()
        self.assertEqual(self.item.genres, ["Action", "Science Fiction"])
        self.assertEqual(self.item.runtime_minutes, 136)
        self.assertEqual(self.item.release_date, date(1999, 3, 31))
        self.assertIsNotNone(self.item.metadata_synced_at)

    def test_apply_if_needed_skips_fresh_items(self):
        """Fresh items are not rewritten on every page view."""
        self.item.metadata_synced_at = timezone.now()
        self.item.save()

        metadata.apply_if_needed(self.item, MOVIE_METADATA)

        self.item.refresh_from_db()
        self.assertEqual(self.item.genres, [])

    @patch("app.providers.services.get_media_metadata")
    def test_sync_item(self, mock_metadata):
        """Syncing fetches the provider metadata and stores it."""
        mock_metadata.return_value = MOVIE_METADATA

        self.assertTrue(metadata.sync_item(self.item))

        self.item.refresh_from_db()
        self.assertEqual(self.item.runtime_minutes, 136)

    @patch("app.providers.services.get_media_metadata")
    def test_sync_item_unknown_to_provider(self, mock_metadata):
        """An item the provider does not know is not retried forever."""
        mock_metadata.side_effect = provider_error(404)

        self.assertTrue(metadata.sync_item(self.item))

        self.item.refresh_from_db()
        self.assertIsNotNone(self.item.metadata_synced_at)
        self.assertEqual(self.item.genres, [])

    @patch("app.providers.services.get_media_metadata")
    def test_sync_item_provider_down_stays_pending(self, mock_metadata):
        """A rate limited or failing provider leaves the item for a later run."""
        for status_code in (429, 503):
            with self.subTest(status_code=status_code):
                mock_metadata.side_effect = provider_error(status_code)

                self.assertFalse(metadata.sync_item(self.item))

                self.item.refresh_from_db()
                self.assertIsNone(self.item.metadata_synced_at)

    @patch("app.providers.services.get_media_metadata")
    def test_sync_pending(self, mock_metadata):
        """The batch syncs provider items and stamps manual ones."""
        mock_metadata.return_value = MOVIE_METADATA
        fakes.make_item(MediaTypes.MOVIE.value, "604")
        manual = fakes.make_item(
            MediaTypes.MOVIE.value,
            "manual-1",
            source=Sources.MANUAL.value,
        )

        remaining = metadata.sync_pending()

        self.assertEqual(remaining, 0)
        self.assertEqual(mock_metadata.call_count, 2)
        manual.refresh_from_db()
        self.assertIsNotNone(manual.metadata_synced_at)

    @patch("app.providers.services.get_media_metadata")
    def test_sync_pending_respects_limit(self, mock_metadata):
        """A batch stops at its limit and reports what is left."""
        mock_metadata.return_value = MOVIE_METADATA
        fakes.make_item(MediaTypes.MOVIE.value, "604")
        fakes.make_item(MediaTypes.MOVIE.value, "605")

        self.assertEqual(metadata.sync_pending(limit=2), 1)

    @patch("app.providers.services.get_media_metadata")
    def test_sync_pending_stops_when_provider_is_down(self, mock_metadata):
        """A provider outage does not burn through the whole queue."""
        mock_metadata.side_effect = provider_error(503)
        fakes.make_item(MediaTypes.MOVIE.value, "604")

        self.assertEqual(metadata.sync_pending(), 2)
        self.assertEqual(mock_metadata.call_count, 1)

    def test_sync_season_fills_episodes(self):
        """Syncing a season also stores runtime and air date on its episodes."""
        fakes.patch_metadata(self, episodes=3, runtime=42)
        season_item = fakes.make_item(
            MediaTypes.SEASON.value,
            "100",
            season_number=1,
        )
        episode_item = fakes.make_item(
            MediaTypes.EPISODE.value,
            "100",
            season_number=1,
            episode_number=2,
        )

        self.assertTrue(metadata.sync_item(season_item))

        episode_item.refresh_from_db()
        self.assertEqual(episode_item.runtime_minutes, 42)
        self.assertEqual(episode_item.release_date, date(2020, 1, 2))
        self.assertEqual(episode_item.genres, ["Drama"])
        self.assertIsNotNone(episode_item.metadata_synced_at)

    @patch("app.tasks.sync_item_metadata.delay")
    def test_queue_sync_is_off_under_test(self, mock_delay):
        """Tests run tasks inline, so queueing must not reach the providers."""
        metadata.queue_sync()

        mock_delay.assert_not_called()

    @patch("app.metadata.queue_sync")
    @patch("app.providers.services.get_media_metadata")
    def test_task_requeues_while_it_makes_progress(self, mock_metadata, mock_queue):
        """A batch that leaves work behind asks for another run."""
        mock_metadata.return_value = MOVIE_METADATA
        fakes.make_item(MediaTypes.MOVIE.value, "604")
        one_item_batch = partial(metadata.sync_pending, limit=1)

        with patch("app.metadata.sync_pending", side_effect=one_item_batch):
            self.assertEqual(tasks.sync_item_metadata(), 1)
            mock_queue.assert_called_once()

            mock_queue.reset_mock()
            self.assertEqual(tasks.sync_item_metadata(), 0)
            mock_queue.assert_not_called()

    @patch("app.metadata.queue_sync")
    @patch("app.providers.services.get_media_metadata")
    def test_task_does_not_loop_when_stuck(self, mock_metadata, mock_queue):
        """A provider outage waits for the next scheduled run."""
        mock_metadata.side_effect = provider_error(429)

        self.assertEqual(tasks.sync_item_metadata(), 1)

        mock_queue.assert_not_called()
