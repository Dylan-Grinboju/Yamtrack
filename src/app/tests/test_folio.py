"""Regression checks for the per-medium library, using no live provider data."""

from datetime import timedelta
from unittest.mock import patch

from django.test import TestCase
from django.urls import reverse
from django.utils import timezone
from requests import Timeout

from app import folio
from app.models import TV, Book, Episode, Game, Item, ReadingPick, Season, Status
from app.tests import fakes
from events.calendar.main import save_events
from events.calendar.tv import process_season_episodes
from events.models import Event, SentinelDatetime
from lists.models import CustomList
from users.models import User


class FolioTests(TestCase):
    """Exercise the real queries and action endpoints with two separate users."""

    def setUp(self):
        """Isolate the test calendar from provider refresh jobs."""
        self.user = User.objects.create_user("reader")
        self.other = User.objects.create_user("other")
        self.client.force_login(self.user)
        self.enterContext(patch.object(Item, "fetch_releases"))
        fakes.patch_metadata(self)
        self.now = timezone.now()
        self.past = self.now - timedelta(days=1)
        self.future = self.now + timedelta(days=1)

    def book(self, number, status=Status.PLANNING):
        """Create a tracking entry."""
        item = fakes.make_item("book", str(number), title=f"Book {number}")
        return Book.objects.create(user=self.user, item=item, status=status)

    def change(self, entry, status, **extra):
        """Apply the quick action for one entry."""
        return self.client.post(
            reverse("folio_status", args=[entry.item.media_type, entry.pk]),
            {"status": status, **extra},
        )

    def library(self, kind, **params):
        """Load the signed-in user's media tab."""
        return self.client.get(
            reverse("medialist", args=[self.user.username, kind]), params
        )

    @patch("app.providers.services.search")
    def test_suggestions_respect_account_and_source(self, search):
        """Scope recent items to this user and leave submitted preferences intact."""
        url = reverse("search_suggestions")
        self.book(1)
        Book.objects.create(
            user=self.other, item=fakes.make_item("book", "2"), status=Status.PLANNING
        )
        recent = self.client.get(url, {"media_type": "book"})
        self.assertEqual([row["title"] for row in recent.json()["results"]], ["Book 1"])
        self.assertIn("no-store", recent["Cache-Control"])
        params = {"media_type": "book", "q": " Gatsby ", "source": "openlibrary"}
        wrong = self.client.get(url, {**params, "source": "tmdb"})
        self.assertEqual(wrong.status_code, 400)
        self.assertEqual(
            self.client.get(url, {"media_type": "season"}).status_code, 404
        )
        search.assert_not_called()
        search.return_value = {
            "results": [
                {
                    "media_id": "OL123M",
                    "media_type": "book",
                    "source": "openlibrary",
                    "title": "The Great Gatsby",
                    "author": "F. Scott Fitzgerald",
                    "year": 1925,
                }
            ]
        }
        row = self.client.get(url, params).json()["results"][0]
        search.assert_called_once_with("book", "Gatsby", 1, "openlibrary")
        self.assertIn("/openlibrary/book/OL123M/", row["url"])
        self.assertEqual(row["year"], 1925)
        self.assertEqual(row["author"], "F. Scott Fitzgerald")
        self.user.refresh_from_db()
        self.assertEqual(self.user.last_search_type, "tv")
        self.user.book_enabled = False
        self.user.save(update_fields=["book_enabled"])
        self.assertEqual(self.client.get(url, params).status_code, 404)
        self.client.logout()
        self.assertEqual(self.client.get(url, params).status_code, 302)

    @patch("app.providers.services.search")
    def test_all_suggestions(self, search):
        """Give exact titles priority and preserve matches if one source fails."""

        def results(kind, _query, _page, source):
            if kind == "game":
                raise Timeout
            return {
                "results": [
                    {
                        "title": "Dune" if kind == "book" and i == 1 else f"{kind} {i}",
                        "media_type": kind,
                        "media_id": str(i),
                        "source": source,
                    }
                    for i in range(10)
                ]
            }

        search.side_effect = results
        url = reverse("search_suggestions")
        found = self.client.get(url, {"q": "dune", "media_type": "all"}).json()
        self.assertTrue(found["partial"])
        self.assertEqual(found["results"][0]["title"], "Dune")
        self.assertEqual(len(found["results"]), 8)
        self.assertIn("Movie", {row["type"] for row in found["results"]})
        failed = self.client.get(url, {"q": "dune", "media_type": "game"}).json()
        self.assertEqual(failed, {"results": [], "partial": True})

    def test_existing_user_can_opt_in(self):
        """An existing account keeps its theme until explicitly switched."""
        self.user.theme = "matte-black"
        self.user.save(update_fields=["theme"])
        self.assertContains(self.client.get("/"), "Switch to Folio")
        self.assertEqual(self.client.get(reverse("folio_enable")).status_code, 405)
        self.client.post(reverse("folio_enable"))
        self.user.refresh_from_db()
        self.assertEqual(self.user.theme, "folio")
        self.assertContains(self.client.get("/"), "Up next on TV")

    def test_date_added_tie(self):
        """Entries added within the same clock tick keep their insertion order."""
        first = self.book(1)
        second = self.book(2)
        Book.objects.filter(user=self.user).update(created_at=self.now)
        page = self.library("book", sort="created_at")
        self.assertEqual(list(page.context["media_list"]), [second, first])

    def test_calendar_refresh(self):
        """A calendar update enriches existing events without duplicating them."""
        item = fakes.make_item("season", "100", season_number=1)
        old = Event.objects.create(item=item, content_number=1, datetime=self.past)
        episode = {
            "episode_number": 1,
            "name": "Pilot",
            "air_date": self.past.date().isoformat(),
            "runtime": 42,
            "still_path": "/pilot.jpg",
        }
        pending = []
        process_season_episodes(
            item, {"season_number": 1, "episodes": [episode]}, pending
        )
        save_events(pending)
        self.assertEqual(Event.objects.get(item=item), old)
        old.refresh_from_db()
        self.assertEqual(old.episode_title, "Pilot")
        self.assertTrue(old.episode_image.endswith("/pilot.jpg"))
        self.assertEqual(old.episode_minutes, 42)

    def test_home(self):
        """Show one read and group only relevant upcoming media."""
        self.book(1, Status.IN_PROGRESS)
        queued = self.book(2)
        self.change(queued, folio.NEXT)
        for owner, key in [(self.user, "My game"), (self.other, "Hidden game")]:
            game = fakes.make_item("game", key, title=key)
            Game.objects.create(user=owner, item=game, status=Status.PLANNING)
            Event.objects.create(item=game, datetime=self.future)
        forbidden = self.book(3, Status.DROPPED)
        Event.objects.create(item=forbidden.item, datetime=self.future)
        Event.objects.create(item=queued.item, datetime=SentinelDatetime.max_datetime())
        page = self.client.get("/")
        self.assertContains(page, "Book 1")
        self.assertContains(page, "My game")
        upcoming = self.library("game", view="Coming soon")
        self.assertContains(upcoming, "My game")
        self.assertNotContains(upcoming, "Hidden game")
        # The status dialog may offer Backlog, but no backlog shelf is rendered.
        for text in [
            "Book 2",
            "Book 3",
            "Hidden game",
            "Next to read",
            "<h2>Backlog</h2>",
        ]:
            self.assertNotContains(page, text)
        self.assertEqual(list(page.context["release_groups"]), list(folio.TABS))

    def test_shortlist_and_confirmed_swap(self):
        """Protect the shortlist cap and a concurrently changed current book."""
        first = self.book(1, Status.IN_PROGRESS)
        backlog = [self.book(i) for i in range(2, 7)]
        for book in backlog:
            self.change(book, folio.NEXT)
        self.assertEqual(list(folio.picks(self.user)), backlog[:4])
        self.assertEqual(
            self.library("book", status="Planning")
            .context["media_list"]
            .paginator.count,
            1,
        )
        self.assertEqual(
            self.library("book", view=folio.NEXT).context["media_list"].paginator.count,
            4,
        )
        self.change(backlog[0], Status.IN_PROGRESS)
        self.assertEqual(folio.current_book(self.user), first)
        self.change(backlog[0], Status.IN_PROGRESS, replace=first.id)
        first.refresh_from_db()
        self.assertEqual(first.status, Status.PAUSED)
        self.assertEqual(folio.current_book(self.user), backlog[0])
        self.assertEqual(ReadingPick.objects.count(), 3)
        self.change(backlog[1], Status.PLANNING)
        self.assertEqual(ReadingPick.objects.count(), 2)
        self.assertContains(self.library("book"), "Book 2")

    def test_reading_dates(self):
        """Record reading transitions and keep the first start across pauses."""
        book = self.book(1)
        self.change(book, Status.IN_PROGRESS)
        book.refresh_from_db()
        self.assertEqual(timezone.localdate(book.start_date), timezone.localdate())
        self.assertIsNone(book.end_date)
        self.assertContains(self.client.get("/"), "Started ")
        self.change(book, Status.PAUSED)
        start = book.start_date - timedelta(days=8)
        Book.objects.filter(pk=book.pk).update(start_date=start)
        self.change(book, Status.IN_PROGRESS)
        self.change(book, Status.COMPLETED)
        book.refresh_from_db()
        self.assertEqual(book.start_date, start)
        self.assertEqual(timezone.localdate(book.end_date), timezone.localdate())
        for layout in ("grid", "table"):
            page = self.library("book", status=Status.COMPLETED, layout=layout)
            self.assertContains(page, "<b>8 days</b>")
        item = book.item
        details = reverse(
            "media_details", args=[item.source, "book", item.media_id, "book"]
        )
        with patch("app.providers.services.get_media_metadata") as metadata:
            metadata.return_value = {
                "media_type": "book",
                "source": item.source,
                "media_id": item.media_id,
                "title": item.title,
                "image": item.image,
            }
            self.assertContains(self.client.get(details), "8 days")

    def test_imported_dates(self):
        """An incomplete or reversed range never implies a reading duration."""
        book = self.book(1, Status.COMPLETED)
        book.end_date = self.now
        book.save()
        self.assertContains(self.library("book", status="All"), "Finished ")
        self.assertEqual(book.reading_duration, "")
        book.start_date = self.future
        self.assertEqual(book.reading_duration, "")
        book.start_date = self.now
        self.assertEqual(book.reading_duration, "Same day")
        book.start_date = self.past
        self.assertEqual(book.reading_duration, "1 day")

    def test_dnf_archive_and_scores(self):
        """Scores and state changes belong only to their own tracking entry."""
        book = self.book(1, Status.IN_PROGRESS)
        game = Game.objects.create(
            item=fakes.make_item("game"), user=self.user, status=Status.PLANNING
        )
        for entry, label in [(book, "DNF"), (game, "Archived")]:
            self.change(entry, Status.DROPPED)
            entry.refresh_from_db()
            self.assertEqual(entry.status, Status.DROPPED)
            self.assertIsNone(entry.end_date)
            self.assertContains(self.library(entry.item.media_type), label)
        self.change(game, Status.COMPLETED)
        game.refresh_from_db()
        self.assertIsNotNone(game.end_date)
        url = reverse("update_media_score", args=["book", book.pk])
        for value in (1, 7.5, 10, ""):
            self.assertEqual(
                self.client.post(url, {"score": value}).json()["score"], value or None
            )
        for value in ("NaN", -1, 11, "bad"):
            self.assertEqual(self.client.post(url, {"score": value}).status_code, 400)
        self.client.force_login(self.other)
        self.assertEqual(self.change(game, Status.PLANNING).status_code, 404)
        self.assertEqual(self.client.post(url, {"score": 7}).status_code, 404)

    def test_membership(self):
        """List membership is independent of tracking and respects collaborators."""
        book = self.book(1)
        self.book(2)
        other_item = fakes.make_item("game", "3")
        private = CustomList.objects.create(owner=self.other, name="Private")
        shared = CustomList.objects.create(owner=self.other, name="Shared")
        shared.collaborators.add(self.user)
        shared.items.add(other_item)
        url = reverse("memberships", args=[book.item_id])
        self.client.post(
            url, {"selected": [private.pk, shared.pk], "new_list": "Favorites"}
        )
        self.assertFalse(private.items.exists())
        self.assertEqual(shared.items.count(), 2)
        self.assertContains(self.library("book"), "Favorites")
        self.assertEqual(self.library("book", collection=private.pk).status_code, 404)
        page = self.library("book", collection=shared.pk)
        self.assertEqual(page.context["total"], 1)
        self.assertContains(page, "Book 1")
        self.assertNotContains(page, "Book 2")
        self.client.post(url, {"initial": [shared.pk]})
        self.assertEqual(list(shared.items.all()), [other_item])
        book.refresh_from_db()
        self.assertEqual(book.status, Status.PLANNING)

    def test_resume_partial_tv_import(self):
        """Ignore untracked older seasons, never fill in their history."""
        tv = TV(
            user=self.user, item=fakes.make_item("tv", "100"), status=Status.IN_PROGRESS
        )
        tv.save_base()
        first = fakes.make_item("season", "100", season_number=1)
        second = fakes.make_item("season", "100", season_number=2)
        later = Season.objects.create(
            user=self.user, item=second, related_tv=tv, status=Status.IN_PROGRESS
        )
        for item in (first, second):
            for number in (1, 2):
                Event.objects.create(
                    item=item, content_number=number, datetime=self.past
                )
        Episode.objects.bulk_create(
            [
                Episode(
                    related_season=later,
                    item=later.get_episode_item(1),
                    end_date=self.past,
                )
            ]
        )
        self.assertEqual(folio.shows_for(self.user)[0].next_up.code, "S02 E02")
        self.assertEqual(Episode.objects.count(), 1)
        # Starting the earlier season explicitly makes its gaps relevant again.
        earlier = Season.objects.create(
            user=self.user, item=first, related_tv=tv, status=Status.IN_PROGRESS
        )
        earlier.watch(2, self.now)
        self.assertEqual(folio.shows_for(self.user)[0].next_up.code, "S01 E01")

    def test_last_play_ignores_skips_and_import_order(self):
        """Undated watches count as activity, whereas skips don't."""
        recent = fakes.make_season(self.user)
        older = fakes.make_season(self.user, "101")
        recent.watch(1, self.now)
        older.watch(1, self.past)
        older.skip(2)
        self.assertEqual(
            [show.last_play for show in folio.shows_for(self.user)],
            [self.now, self.past],
        )
        skipped = fakes.make_season(self.user, "102")
        skipped.skip(1)

        def caught_up():
            return {show.pk for show in folio.shows_for(self.user) if show.caught_up}

        self.assertNotIn(skipped.related_tv_id, caught_up())
        skipped.watch(2, None)
        self.assertIn(skipped.related_tv_id, caught_up())

    def test_tv_details_without_runtime(self):
        """A show with an episode count but no runtime still has a unit."""
        fakes.make_season(self.user)
        metadata = fakes.patch_metadata(self)
        show = metadata("tv", "100", "tmdb")
        show["related"] = {}
        metadata.side_effect = None
        metadata.return_value = show
        page = self.client.get("/details/tmdb/tv/100/test-show")
        self.assertContains(page, "episodes")

    def test_release_year_and_grid_dates(self):
        """Calendar dates and timestamp ranges use the same preferred format."""
        book = self.book(1)
        future = self.now + timedelta(days=370)
        Event.objects.create(item=book.item, datetime=future)
        filtered = self.library("book", view="Coming soon", search="Missing")
        self.assertEqual(filtered.context["states"][-1][-1], 0)
        for response in (
            self.client.get("/"),
            self.library("book", view="Coming soon"),
        ):
            self.assertContains(response, timezone.localdate(future).isoformat())
        book.start_date = self.past
        book.end_date = self.now
        book.status = Status.COMPLETED
        book.save()
        page = self.library("book", status="All", layout="grid")
        for day in (self.past, self.now):
            self.assertContains(page, f">{timezone.localdate(day).isoformat()}</time>")

    def test_premiere_and_stale_click(self):
        """A planned show can start at episode one without a tracked season."""
        tv = TV.objects.create(
            user=self.user, item=fakes.make_item("tv", "100"), status=Status.PLANNING
        )
        item = fakes.make_item("season", "100", season_number=1)
        first = Event.objects.create(item=item, content_number=1, datetime=self.past)
        Event.objects.create(item=item, content_number=2, datetime=self.past)
        Event.objects.create(item=item, content_number=3, datetime=self.future)
        self.assertEqual(self.client.get("/").context["premieres"][0].next_up, first)
        url = reverse("folio_watched", args=[tv.pk, first.pk])
        self.client.post(url)
        self.client.post(url)
        self.assertEqual(Episode.objects.count(), 1)
        self.assertEqual(
            self.client.get("/").context["continuing"][0].next_up.content_number, 2
        )
        tv.seasons.get().skip(2)
        page = self.client.get("/")
        self.assertFalse(page.context["continuing"])
        self.assertFalse(page.context["premieres"])
        self.assertEqual(
            page.context["release_groups"]["tv"]["items"][0].code, "S01 E03"
        )
        self.assertEqual(
            self.library("tv", view=folio.CAUGHT).context["media_list"].paginator.count,
            1,
        )
