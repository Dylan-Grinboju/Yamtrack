from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from app import episodes, history_processor
from app.models import Episode, MediaTypes, Sources, Status
from app.tests import fakes

OTHER_CREDENTIALS = {"username": "other", "password": "12345"}


class ManualSeasonTests(TestCase):
    """Manual seasons and their parent show must share the original source."""

    def test_manual_tracking(self):
        """Exercise the real manual provider and the repeat lookup."""
        user = get_user_model().objects.create_user("reader")
        show = fakes.make_item("tv", "101", source=Sources.MANUAL)
        item = fakes.make_item("season", "101", season_number=1, source=Sources.MANUAL)
        episode = fakes.make_item(
            "episode", "101", season_number=1, episode_number=1, source=Sources.MANUAL
        )
        season = episodes.get_or_create_season(user, "101", Sources.MANUAL, 1)
        self.assertEqual(season.item, item)
        self.assertEqual(season.related_tv.item, show)
        self.assertEqual(season.watch(1, timezone.now()).item, episode)
        self.assertEqual(
            episodes.get_or_create_season(user, "101", Sources.MANUAL, 1), season
        )


class EpisodeDatesTests(TestCase):
    """Test working out the watch dates of a bulk edit."""

    def setUp(self):
        """Use the episodes of the fake season."""
        self.metadata = fakes.season_metadata(episodes=4)["episodes"]

    def test_spread_dates(self):
        """Dates are spread evenly, both ends included."""
        start = datetime(2026, 5, 1, tzinfo=UTC)
        end = datetime(2026, 5, 7, tzinfo=UTC)

        dates = episodes.spread_dates(start, end, 3)

        self.assertEqual(dates, [start, datetime(2026, 5, 4, tzinfo=UTC), end])
        self.assertEqual(episodes.spread_dates(start, end, 1), [start])
        self.assertEqual(episodes.spread_dates(start, end, 0), [])
        # a range that runs backwards collapses to its start
        self.assertEqual(episodes.spread_dates(end, start, 2), [end, end])

    def test_resolve_dates_by_mode(self):
        """Each date mode gives one date per episode."""
        air = episodes.resolve_dates(self.metadata, "air")
        self.assertEqual([date.day for date in air], [1, 2, 3, 4])
        self.assertEqual(air[0].year, 2020)

        custom = episodes.resolve_dates(self.metadata, "custom", custom="2026-03-05")
        self.assertEqual({date.date().isoformat() for date in custom}, {"2026-03-05"})

        spread = episodes.resolve_dates(
            self.metadata,
            "spread",
            start="2026-05-01",
            end="2026-05-07",
        )
        self.assertEqual([date.day for date in spread], [1, 3, 5, 7])

        self.assertEqual(
            episodes.resolve_dates(self.metadata, "none"),
            [None, None, None, None],
        )

        now = episodes.resolve_dates(self.metadata, "now")
        self.assertLess(timezone.now() - now[0], timedelta(minutes=2))

    def test_resolve_spread_with_one_end_missing(self):
        """A spread with a single date uses it for every episode."""
        dates = episodes.resolve_dates(self.metadata, "spread", start="2026-05-01")

        self.assertEqual({date.day for date in dates}, {1})

    def test_to_datetime(self):
        """Dates, datetimes and ISO strings become aware datetimes."""
        self.assertIsNone(episodes.to_datetime(""))
        self.assertIsNone(episodes.to_datetime("not a date"))
        self.assertTrue(timezone.is_aware(episodes.to_datetime("2026-05-01")))
        aware = datetime(2026, 5, 1, 20, 0, tzinfo=UTC)
        self.assertEqual(episodes.to_datetime(aware), aware)

    def test_annotate(self):
        """Episodes learn about watches, skips, ratings and earlier gaps."""
        watched = SimpleNamespace(skipped=False, score=8)
        skipped = SimpleNamespace(skipped=True, score=None)
        rows = [
            {"episode_number": 1, "air_date": "2020-01-01", "history": [watched]},
            {"episode_number": 2, "air_date": "2020-01-02", "history": []},
            {"episode_number": 3, "air_date": "2020-01-03", "history": [skipped]},
            {"episode_number": 4, "air_date": "2020-01-04", "history": []},
        ]

        episodes.annotate(rows)

        self.assertEqual(rows[0]["watches"], [watched])
        self.assertEqual(rows[0]["score"], 8)
        self.assertFalse(rows[0]["skipped"])
        self.assertTrue(rows[2]["skipped"])
        self.assertEqual(rows[2]["watches"], [])
        self.assertEqual(
            [row["earlier_unwatched"] for row in rows],
            [0, 0, 1, 1],
        )


class EpisodeActionsTests(TestCase):
    """Test watching, skipping, rating and undoing episodes."""

    def setUp(self):
        """Create a user tracking a five episode season."""
        self.credentials = {"username": "test", "password": "12345"}
        self.user = get_user_model().objects.create_user(**self.credentials)
        self.client.login(**self.credentials)
        fakes.patch_metadata(self, episodes=5)
        self.season = fakes.make_season(self.user)
        self.post_data = {
            "media_id": self.season.item.media_id,
            "source": Sources.TMDB.value,
            "season_number": 1,
        }

    def numbers(self, **filters):
        """Return the episode numbers that have an entry."""
        return sorted(
            Episode.objects.filter(
                related_season=self.season,
                **filters,
            ).values_list("item__episode_number", flat=True),
        )

    def test_watch_many_skips_watched_episodes(self):
        """Episodes that were already watched are left alone."""
        now = timezone.now()
        episodes.watch_many(self.season, [1], [now])

        created = episodes.watch_many(self.season, [2, 1, 3], [now, now, now])

        self.assertEqual(len(created), 2)
        self.assertEqual(self.numbers(), [1, 2, 3])

    def test_watch_stores_episode_metadata(self):
        """A new episode item remembers its runtime and air date."""
        episode = self.season.watch(2, timezone.now())

        self.assertEqual(episode.item.runtime_minutes, 30)
        self.assertEqual(episode.item.release_date.isoformat(), "2020-01-02")

    def test_watch_previous(self):
        """Marking previous fills the gap before an episode, not after it."""
        episodes.watch_many(self.season, [2], [timezone.now()])

        created = episodes.watch_previous(
            self.season,
            4,
            episodes.get_season_metadata(self.season),
        )

        self.assertEqual([entry.item.episode_number for entry in created], [1, 3])
        self.assertEqual(self.numbers(), [1, 2, 3])

    def test_skip(self):
        """A skip counts towards progress but is not a watch."""
        created = episodes.skip_many(self.season, [1, 2])

        self.assertEqual(len(created), 2)
        self.assertEqual(self.numbers(skipped=True), [1, 2])
        self.season.refresh_from_db()
        self.assertEqual(self.season.progress, 2)
        # an episode that has an entry is not skipped again
        self.assertEqual(episodes.skip_many(self.season, [2]), [])

    def test_watching_a_skipped_episode_replaces_the_marker(self):
        """Watching after skipping leaves one real watch and keeps the rating."""
        episodes.skip_many(self.season, [1])
        episodes.set_score(self.season, 1, 7)

        self.season.watch(1, timezone.now())

        entries = Episode.objects.filter(related_season=self.season)
        self.assertEqual(entries.count(), 1)
        self.assertFalse(entries[0].skipped)
        self.assertEqual(entries[0].score, 7)

    def test_skipping_the_finale_completes_the_season(self):
        """A season can be finished with skipped episodes."""
        episodes.skip_many(self.season, [1, 2, 3, 4, 5])

        self.season.refresh_from_db()
        self.assertEqual(self.season.status, Status.COMPLETED.value)

    def test_unwatch_many(self):
        """Removing entries only touches the chosen episodes."""
        now = timezone.now()
        episodes.watch_many(self.season, [1, 2, 3], [now, now, now])

        self.assertEqual(episodes.unwatch_many(self.season, [2, 3]), 2)
        self.assertEqual(self.numbers(), [1])

    def test_set_score(self):
        """Only episodes with an entry can be rated, rewatches share it."""
        self.assertFalse(episodes.set_score(self.season, 1, 8))

        self.season.watch(1, timezone.now())
        self.season.watch(1, timezone.now())
        self.assertTrue(episodes.set_score(self.season, 1, 8))

        scores = Episode.objects.filter(related_season=self.season).values_list(
            "score",
            flat=True,
        )
        self.assertEqual(list(scores), [8, 8])

    def test_episode_score_view(self):
        """The rating endpoint sets, clears and validates scores."""
        self.season.watch(1, timezone.now())
        url = reverse("episode_score")

        response = self.client.post(
            url,
            {**self.post_data, "episode_number": 1, "score": "9"},
        )
        self.assertEqual(response.json(), {"success": True, "score": 9.0})
        self.assertEqual(Episode.objects.get().score, 9)

        self.client.post(url, {**self.post_data, "episode_number": 1, "score": ""})
        self.assertIsNone(Episode.objects.get().score)

        for data in (
            {"episode_number": 1, "score": "11"},
            {"episode_number": 1, "score": "great"},
            {"episode_number": 2, "score": "5"},
            {"score": "5"},
        ):
            with self.subTest(data=data):
                response = self.client.post(url, {**self.post_data, **data})
                self.assertEqual(response.status_code, 400)

    def test_bulk_watch_spread_and_undo(self):
        """A bulk watch spreads the dates and its toast can undo it."""
        response = self.client.post(
            reverse("episodes_bulk"),
            {
                **self.post_data,
                "action": "watch",
                "date_mode": "spread",
                "date_start": "2026-05-01",
                "date_end": "2026-05-05",
                "episode_numbers": [1, 2, 3],
            },
            follow=True,
        )

        dates = Episode.objects.filter(related_season=self.season).values_list(
            "end_date",
            flat=True,
        )
        self.assertEqual(sorted(date.day for date in dates), [1, 3, 5])
        message = str(next(iter(response.context["messages"])))
        self.assertIn("Watched 3 episodes", message)
        self.assertIn("Undo", message)

        self.client.post(
            reverse("episodes_undo"),
            {"episode_ids": list(Episode.objects.values_list("id", flat=True))},
        )
        self.assertEqual(self.numbers(), [])

    def test_bulk_skip_and_unwatch(self):
        """The bulk editor can skip episodes and remove their entries again."""
        url = reverse("episodes_bulk")

        self.client.post(
            url,
            {**self.post_data, "action": "skip", "episode_numbers": [4, 5]},
        )
        self.assertEqual(self.numbers(skipped=True), [4, 5])

        self.client.post(
            url,
            {**self.post_data, "action": "unwatch", "episode_numbers": [4]},
        )
        self.assertEqual(self.numbers(), [5])

    def test_bulk_rejects_bad_requests(self):
        """Missing episodes or unknown actions are refused."""
        url = reverse("episodes_bulk")
        for data in (
            {"action": "watch"},
            {"action": "explode", "episode_numbers": [1]},
            {"action": "watch", "date_mode": "someday", "episode_numbers": [1]},
            {"action": "watch", "episode_numbers": ["one"]},
        ):
            with self.subTest(data=data):
                response = self.client.post(url, {**self.post_data, **data})
                self.assertEqual(response.status_code, 400)

    def test_undo_ignores_other_users(self):
        """Undo cannot remove someone else's episodes."""
        entry = self.season.watch(1, timezone.now())
        other = get_user_model().objects.create_user(**OTHER_CREDENTIALS)
        self.client.force_login(other)

        self.client.post(reverse("episodes_undo"), {"episode_ids": [entry.id]})

        self.assertTrue(Episode.objects.filter(id=entry.id).exists())

    def test_episode_save_marks_previous(self):
        """Tracking an episode can catch up on the ones before it."""
        response = self.client.post(
            reverse("episode_save"),
            {
                **self.post_data,
                "episode_number": 3,
                "end_date": "2026-05-01",
                "mark_previous": "1",
            },
            follow=True,
        )

        self.assertEqual(self.numbers(), [1, 2, 3])
        message = str(next(iter(response.context["messages"])))
        self.assertIn("Watched S01E03 and 2 episodes before it", message)

    def test_episode_save_without_mark_previous(self):
        """Without the option only the chosen episode is tracked."""
        self.client.post(
            reverse("episode_save"),
            {**self.post_data, "episode_number": 3, "end_date": "2026-05-01"},
        )

        self.assertEqual(self.numbers(), [3])

    def test_review_belongs_to_one_watch(self):
        """Writing and clearing a review must not log another watch."""
        self.client.post(
            reverse("episode_save"),
            {**self.post_data, "episode_number": 2, "review": "First watch"},
        )
        first = Episode.objects.get()
        self.assertEqual(first.review, "First watch")
        repeat = self.season.watch(2, timezone.now())
        self.season.watch(5, timezone.now())
        url = reverse("episode_review", args=[first.pk])
        for review in ("I changed my mind.", ""):
            self.client.post(url, {"review": review})
            first.refresh_from_db()
            self.season.refresh_from_db()
            self.assertEqual(first.review, review)
            self.assertIsNone(first.end_date)
            self.assertEqual(self.season.status, Status.COMPLETED)
            self.assertEqual(self.season.episodes.count(), 3)
            repeat.refresh_from_db()
            self.assertEqual(repeat.review, "")

    def test_review_survives_skip_then_watch(self):
        """The single-episode dialog can record a review with either action."""
        self.client.post(
            reverse("episodes_bulk"),
            {
                **self.post_data,
                "action": "skip",
                "episode_numbers": "2",
                "review": "OK",
            },
        )
        self.assertEqual(Episode.objects.get(skipped=True).review, "OK")
        self.assertEqual(self.season.watch(2, None).review, "OK")

    def test_review_ownership(self):
        """Only the owner can change an episode review."""
        entry = self.season.watch(1, None, review="Mine")
        other = get_user_model().objects.create_user(**OTHER_CREDENTIALS)
        self.client.force_login(other)
        response = self.client.post(
            reverse("episode_review", args=[entry.pk]),
            {"review": "Changed"},
        )
        self.assertEqual(response.status_code, 404)
        entry.refresh_from_db()
        self.assertEqual(entry.review, "Mine")

    def test_season_page_shows_episode_tools(self):
        """The season page offers the bulk editor, ratings and skipped state."""
        episodes.skip_many(self.season, [1])
        self.season.watch(2, timezone.now(), review="My episode review")
        url = reverse(
            "season_details",
            kwargs={
                "source": Sources.TMDB.value,
                "media_id": self.season.item.media_id,
                "title": "test-show",
                "season_number": 1,
            },
        )

        response = self.client.get(url)

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Bulk edit")
        self.assertContains(response, "Rate this episode")
        self.assertContains(response, "My episode review")
        self.assertContains(response, "Skipped")

    def test_history_says_skipped(self):
        """The activity history tells a skip from a watch."""
        info = {"episode_number": 4}
        skipped = SimpleNamespace(history_type="+", skipped=True)
        watched = SimpleNamespace(history_type="+", skipped=False)

        self.assertEqual(
            history_processor._episode_changes(skipped, info)[0]["description"],
            "Skipped episode 4",
        )
        self.assertEqual(
            history_processor._episode_changes(watched, info)[0]["description"],
            "Watched episode 4",
        )

    def test_skipped_episodes_do_not_count_as_watched(self):
        """Statistics leave skipped episodes out of the episode counts."""
        self.season.watch(1, datetime(2026, 5, 1, tzinfo=UTC))
        episodes.skip_many(self.season, [2])

        response = self.client.get(reverse("statistics"))

        consumption = {
            stat["media_type"]: stat["value"]
            for stat in response.context["consumption_stats"]
        }
        self.assertEqual(consumption[MediaTypes.SEASON.value], 1)
