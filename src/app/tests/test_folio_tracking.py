"""Reading dates, rereads, scoped random picks and Coming soon counts."""

from datetime import timedelta
from unittest.mock import patch
from urllib.parse import quote

from django.contrib.messages import get_messages
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from app import folio
from app.models import Book, Game, Item, ReadingPick, Status
from app.tests import fakes
from events.models import Event
from lists.models import CustomList
from users.models import User


class TrackingTests(TestCase):
    """Exercise the real endpoints with offline provider data."""

    def setUp(self):
        """Use the Folio layout and keep release refreshes offline."""
        self.user = User.objects.create_user("reader", theme="folio")
        self.other = User.objects.create_user("other", theme="folio")
        self.client.force_login(self.user)
        self.enterContext(patch.object(Item, "fetch_releases"))
        fakes.patch_metadata(self)
        self.now = timezone.now().replace(second=0, microsecond=0)
        self.future = self.now + timedelta(days=5)

    def book(self, number, status=Status.PLANNING, user=None, **fields):
        """Create a tracked book."""
        item = Item.objects.filter(media_type="book", media_id=str(number)).first()
        item = item or fakes.make_item("book", str(number), title=f"Book {number}")
        return Book.objects.create(
            user=user or self.user, item=item, status=status, **fields
        )

    def change(self, entry, status, **extra):
        """Apply the Folio quick action."""
        return self.client.post(
            reverse("folio_status", args=[entry.item.media_type, entry.pk]),
            {"status": status, **extra},
        )

    def bulk(self, status, *entries):
        """Apply the detailed table's bulk status action."""
        return self.client.post(
            reverse("bulk_edit", args=["book"]),
            {
                "action": "status",
                "status_value": status,
                "instance_ids": [entry.pk for entry in entries],
            },
        )

    def library(self, kind="book", **params):
        """Load the signed-in user's Folio tab."""
        return self.client.get(
            reverse("medialist", args=[self.user.username, kind]), params
        )

    def reads(self, entry):
        """Return every read of an entry's book, oldest first."""
        return list(
            Book.objects.filter(user=entry.user, item=entry.item).order_by(
                "created_at", "pk"
            )
        )

    # Bulk edit dates (audit 3)

    def test_bulk_status_records_dates(self):
        """A bulk start and finish fill the same dates as the quick action."""
        first, second = self.book(1), self.book(2)
        self.bulk(Status.IN_PROGRESS, first, second)
        for entry in (first, second):
            entry.refresh_from_db()
            self.assertEqual(entry.status, Status.IN_PROGRESS)
            self.assertEqual(timezone.localdate(entry.start_date), timezone.localdate())
            self.assertIsNone(entry.end_date)
        self.bulk(Status.COMPLETED, first)
        first.refresh_from_db()
        self.assertEqual(timezone.localdate(first.end_date), timezone.localdate())
        self.assertEqual(first.reading_duration, "Same day")

    def test_bulk_status_keeps_imported_dates(self):
        """Partial historical dates are completed, never replaced."""
        started = self.now - timedelta(days=40)
        finished = self.now - timedelta(days=3)
        partial = self.book(1, Status.PAUSED, start_date=started)
        ended = self.book(2, Status.PLANNING, end_date=finished)
        self.bulk(Status.COMPLETED, partial, ended)
        partial.refresh_from_db()
        ended.refresh_from_db()
        self.assertEqual(partial.start_date, started)
        self.assertEqual(timezone.localdate(partial.end_date), timezone.localdate())
        self.assertEqual(ended.end_date, finished)
        self.assertIsNone(ended.start_date)

    def test_bulk_status_ignores_other_users_and_tv_dates(self):
        """Bulk edits stay within the account; derived TV dates are left alone."""
        foreign = self.book(1, user=self.other)
        self.bulk(Status.IN_PROGRESS, foreign)
        foreign.refresh_from_db()
        self.assertEqual(foreign.status, Status.PLANNING)
        self.assertIsNone(foreign.start_date)
        season = fakes.make_season(self.user)
        show = season.related_tv
        response = self.client.post(
            reverse("bulk_edit", args=["tv"]),
            {
                "action": "status",
                "status_value": Status.PAUSED,
                "instance_ids": [show.pk],
            },
        )
        self.assertEqual(response.status_code, 302)
        show.refresh_from_db()
        self.assertEqual(show.status, Status.PAUSED)

    # Rereads (audit 4)

    def test_reread_keeps_finished_record(self):
        """Reading a finished book again starts a separate read with new dates."""
        started = self.now - timedelta(days=30)
        finished = self.now - timedelta(days=13)
        old = self.book(
            1, Status.COMPLETED, start_date=started, end_date=finished, score=8
        )
        self.change(old, Status.IN_PROGRESS)
        old.refresh_from_db()
        self.assertEqual(
            (old.status, old.start_date, old.end_date, old.score),
            (Status.COMPLETED, started, finished, 8),
        )
        _, reread = self.reads(old)
        self.assertEqual(reread.status, Status.IN_PROGRESS)
        self.assertEqual(timezone.localdate(reread.start_date), timezone.localdate())
        self.assertIsNone(reread.end_date)
        self.assertIsNone(reread.score)
        self.assertEqual(folio.current_book(self.user), reread)
        self.change(old, Status.IN_PROGRESS)
        self.assertEqual(len(self.reads(old)), 2)
        self.change(reread, Status.COMPLETED)
        reread.refresh_from_db()
        self.assertEqual(reread.reading_duration, "Same day")
        page = self.library(status=Status.COMPLETED)
        self.assertEqual(page.context["media_list"].paginator.count, 1)
        self.assertEqual(old.history.count(), 1)

    def test_reread_does_not_reuse_older_import(self):
        """An older unfinished record should not replace a fresh read."""
        previous = self.book(1, Status.PAUSED, start_date=self.now - timedelta(days=50))
        finished = self.book(
            1, Status.COMPLETED, end_date=self.now - timedelta(days=20)
        )
        self.change(finished, Status.IN_PROGRESS)
        previous.refresh_from_db()
        self.assertEqual(previous.status, Status.PAUSED)
        self.assertEqual(len(self.reads(finished)), 3)
        self.assertEqual(
            folio.current_book(self.user).start_date.date(), self.now.date()
        )

    def test_reread_through_backlog_and_pause(self):
        """Re-planning a finished book makes one planned read that later resumes."""
        finished = self.now - timedelta(days=2)
        old = self.book(1, Status.COMPLETED, end_date=finished)
        self.change(old, Status.PLANNING)
        self.change(old, Status.PLANNING)
        self.bulk(Status.PLANNING, old)
        _, planned = self.reads(old)
        self.assertEqual(planned.status, Status.PLANNING)
        self.assertIsNone(planned.start_date)
        self.assertIsNone(planned.end_date)
        self.change(planned, folio.NEXT)
        self.assertTrue(ReadingPick.objects.filter(book=planned).exists())
        # Starting from the finished record continues the planned read.
        self.change(old, Status.IN_PROGRESS)
        planned.refresh_from_db()
        self.assertEqual(planned.status, Status.IN_PROGRESS)
        self.assertFalse(ReadingPick.objects.exists())
        start = planned.start_date
        self.change(planned, Status.PAUSED)
        self.change(old, Status.IN_PROGRESS)
        planned.refresh_from_db()
        self.assertEqual(
            (planned.status, planned.start_date), (Status.IN_PROGRESS, start)
        )
        self.assertEqual(len(self.reads(old)), 2)
        old.refresh_from_db()
        self.assertEqual((old.status, old.end_date), (Status.COMPLETED, finished))

    def test_reread_pauses_current_book_and_respects_capacity(self):
        """A reread follows the same confirmation as starting any other book."""
        current = self.book(1, Status.IN_PROGRESS)
        old = self.book(2, Status.COMPLETED, end_date=self.now)
        self.change(old, Status.IN_PROGRESS)
        self.assertEqual(len(self.reads(old)), 1)
        self.change(old, Status.IN_PROGRESS, replace=current.pk)
        current.refresh_from_db()
        self.assertEqual(current.status, Status.PAUSED)
        self.assertEqual(len(self.reads(old)), 2)

    def test_bulk_reread_and_dropped_correction(self):
        """Bulk rereads match the quick action; a DNF correction edits in place."""
        old = self.book(1, Status.COMPLETED, end_date=self.now)
        self.bulk(Status.IN_PROGRESS, old)
        self.bulk(Status.IN_PROGRESS, old)
        _, reread = self.reads(old)
        self.assertEqual(reread.status, Status.IN_PROGRESS)
        self.assertIsNotNone(reread.start_date)
        other = self.book(2, Status.COMPLETED, end_date=self.now)
        self.bulk(Status.DROPPED, other)
        self.assertEqual([entry.status for entry in self.reads(other)], ["Dropped"])

    def test_rewatch_applies_to_other_media(self):
        """Games and films keep finished records too; TV is unique per show."""
        game = Game.objects.create(
            user=self.user,
            item=fakes.make_item("game", "9"),
            status=Status.COMPLETED,
            end_date=self.now - timedelta(days=9),
        )
        self.change(game, Status.IN_PROGRESS)
        self.assertEqual(
            list(
                Game.objects.filter(item=game.item)
                .order_by("pk")
                .values_list("status", flat=True)
            ),
            [Status.COMPLETED, Status.IN_PROGRESS],
        )

    # Random pick (audit 11)

    def pick(self, **params):
        """Draw a random pick and return the redirect target."""
        return self.client.get(reverse("random_pick", args=["book"]), params)

    def test_random_pick_stays_in_custom_list(self):
        """A custom list limits the pool, falling back to its finished titles."""
        dune = self.book(1, Status.COMPLETED)
        for number in range(2, 6):
            self.book(number)
        shelf = CustomList.objects.create(owner=self.user, name="Shelf")
        shelf.items.add(dune.item)
        for _ in range(5):
            response = self.pick(collection=shelf.pk)
            self.assertEqual(response.status_code, 302)
            self.assertIn(f"/{dune.item.media_id}/", response["Location"])
        planned = self.book(6)
        shelf.items.add(planned.item)
        for _ in range(5):
            self.assertIn("/6/", self.pick(collection=shelf.pk)["Location"])
        untracked = fakes.make_item("book", "7", title="Untracked")
        empty = CustomList.objects.create(owner=self.user, name="Wishlist")
        empty.items.add(untracked)
        self.assertIn("/7/", self.pick(collection=empty.pk)["Location"])
        hidden = CustomList.objects.create(owner=self.other, name="Hidden")
        self.assertEqual(self.pick(collection=hidden.pk).status_code, 404)

    def test_random_pick_respects_folio_view(self):
        """Next to read and Coming soon draw only from the titles they show."""
        queued = self.book(1)
        for number in range(2, 6):
            self.book(number)
        self.change(queued, folio.NEXT)
        for _ in range(5):
            self.assertIn("/1/", self.pick(view=folio.NEXT)["Location"])
        soon = self.book(8)
        Event.objects.create(item=soon.item, datetime=self.future)
        for _ in range(5):
            self.assertIn("/8/", self.pick(view="Coming soon")["Location"])
        response = self.pick(view="Coming soon", search="Nothing")
        messages = [str(message) for message in get_messages(response.wsgi_request)]
        self.assertTrue(any("No books" in message for message in messages))

    def test_random_pick_returns_to_scoped_page(self):
        """The tool link returns to the same list view when nothing matches."""
        shelf = CustomList.objects.create(owner=self.user, name="Shelf")
        self.book(1)
        shelf.items.add(self.book(2).item)
        back = f"{reverse('medialist', args=['reader', 'book'])}?collection={shelf.pk}"
        page = self.library(collection=shelf.pk)
        self.assertContains(page, f"next={quote(back, safe='/')}")
        response = self.pick(collection=shelf.pk, genre="Western", next=back)
        self.assertEqual(response["Location"], back)

    # Coming soon counts (audit 12)

    def coming_soon(self, page):
        """Return the Coming soon tab's count."""
        return next(
            count for key, _, count in page.context["states"] if key == "Coming soon"
        )

    def test_coming_soon_count_matches_list_results(self):
        """The tab counts the same scoped rows the results contain."""
        first, second = self.book(1), self.book(2)
        for entry in (first, second):
            Event.objects.create(item=entry.item, datetime=self.future)
        shelf = CustomList.objects.create(owner=self.user, name="Shelf")
        shelf.items.add(first.item)
        page = self.library(view="Coming soon", collection=shelf.pk)
        self.assertEqual(self.coming_soon(page), 1)
        self.assertEqual(page.context["media_list"].paginator.count, 1)
        page = self.library(view="Coming soon")
        self.assertEqual(self.coming_soon(page), 2)
        self.assertEqual(page.context["media_list"].paginator.count, 2)
        self.assertEqual(self.coming_soon(self.library()), 2)

    def test_coming_soon_counts_a_reread_title_once(self):
        """A title with a finished read and a planned reread counts once."""
        old = self.book(1, Status.COMPLETED, end_date=self.now)
        self.change(old, Status.PLANNING)
        Event.objects.create(item=old.item, datetime=self.future)
        self.book(2, Status.DROPPED)
        Event.objects.create(
            item=Item.objects.get(media_type="book", media_id="2"),
            datetime=self.future,
        )
        page = self.library(view="Coming soon")
        self.assertEqual(self.coming_soon(page), 1)
        self.assertEqual(page.context["media_list"].paginator.count, 1)
        # An older planned entry behind a newer finished one, as some imports do.
        self.book(3)
        self.book(3, Status.COMPLETED)
        Event.objects.create(
            item=Item.objects.get(media_type="book", media_id="3"),
            datetime=self.future,
        )
        page = self.library(view="Coming soon")
        self.assertEqual(
            self.coming_soon(page), page.context["media_list"].paginator.count
        )
        shows = self.library("game", view="Coming soon")
        self.assertEqual(self.coming_soon(shows), 0)
