"""Book catalog and private follow coverage without live provider calls."""

from datetime import timedelta
from unittest.mock import patch

from django.core.cache import cache
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from app import folio, metadata, tasks
from app.models import Book, BookFollow, Item, Sources, Status
from app.providers import hardcover
from app.tests import fakes
from users.models import User


class BookFollowTests(TestCase):
    """Exercise the provider, pages and daily refresh as different readers."""

    def setUp(self):
        """Make a book credited to two authors and a translator."""
        cache.clear()
        self.addCleanup(cache.clear)
        self.user = User.objects.create_user("reader")
        self.other = User.objects.create_user("other")
        self.client.force_login(self.user)
        self.enterContext(patch.object(Item, "fetch_releases"))
        self.api = self.enterContext(patch("app.providers.services.api_request"))
        self.date = timezone.localdate() + timedelta(days=9)
        self.row = {
            "id": 12127,
            "slug": "the-broken-eye",
            "title": "The Broken Eye",
            "release_date": self.date.isoformat(),
            "contributions": [
                {"contribution": role, "author": {"id": pk, "name": name}}
                for role, pk, name in [
                    ("Translator", 8, "Translator"),
                    ("Author", 3, "Brent Weeks"),
                    ("Author", 4, "Coauthor"),
                ]
            ],
            "book_series": [
                {"position": 3.5, "series": {"id": 5, "name": "Lightbringer"}}
            ],
        }
        self.author = reverse("book_catalog", args=["author", 3])
        self.series = reverse("book_catalog", args=["series", 5])
        self.library = reverse("medialist", args=["reader", "book"])

    def test_book_links(self):
        """Render each author, series and position with the right catalog ID."""
        self.api.return_value = {"data": {"books_by_pk": self.row}}
        page = self.client.get("/details/hardcover/book/12127/the-broken-eye")
        self.assertContains(page, self.author)
        self.assertContains(page, self.series)
        self.assertContains(page, "Lightbringer #3.5")
        self.assertContains(page, "Coauthor")
        self.assertNotContains(page, "Translator")
        self.row.update(book_series=[], contributions=[])
        self.assertEqual(hardcover.book(2)["series"], [])

    def test_library_author_links(self):
        """Resolve imports by credit, then link directly after a metadata refresh."""
        item = fakes.make_item(
            "book",
            "12127",
            source=Sources.HARDCOVER,
            people=[{"name": "Coauthor", "role": "author"}],
        )
        Book.objects.create(user=self.user, item=item, status=Status.PLANNING)
        legacy = reverse("book_author", args=[12127], query={"name": "Coauthor"})
        page = self.client.get(self.library)
        self.assertContains(page, legacy)
        self.api.assert_not_called()
        self.api.return_value = {"data": {"books_by_pk": self.row}}
        self.assertRedirects(
            self.client.get(legacy), "/books/author/4", fetch_redirect_response=False
        )
        missing = reverse("book_author", args=[12127], query={"name": "Old & Name"})
        self.assertRedirects(
            self.client.get(missing),
            "/search?media_type=book&source=hardcover&q=Old+%26+Name",
            fetch_redirect_response=False,
        )
        metadata.apply(item, hardcover.book(item.media_id))
        self.assertEqual([person["id"] for person in item.people], [3, 4])
        for layout in ("table", "grid"):
            page = self.client.get(self.library, {"layout": layout})
            self.assertContains(page, self.author)
            self.assertNotContains(page, legacy)

    def test_specific_book(self):
        """Planning alone is sufficient, even before a page count is announced."""
        self.api.return_value = {"data": {"books_by_pk": self.row}}
        self.client.post(
            reverse("media_save"),
            {
                "source": Sources.HARDCOVER,
                "media_type": "book",
                "media_id": self.row["id"],
                "status": Status.PLANNING,
                "progress": 0,
            },
        )
        self.assertFalse(BookFollow.objects.exists())
        self.assertEqual(Book.objects.get().item.release_date, self.date)
        self.assertContains(self.client.get("/"), "The Broken Eye")
        self.assertContains(
            self.client.get(self.library, {"view": "Coming soon"}), "The Broken Eye"
        )

    @override_settings(PER_PAGE=1)
    def test_upcoming_pagination(self):
        """Load every page by ID and filter out announcements without a date."""
        self.api.side_effect = [
            {"data": {"books": [self.row]}},
            {"data": {"books": [{**self.row, "id": 101}]}},
            {"data": {"books": []}},
        ]
        upcoming = hardcover.upcoming("author", 3)
        self.assertEqual([row["media_id"] for row in upcoming], ["12127", "101"])
        pages = [call.kwargs["params"]["variables"] for call in self.api.call_args_list]
        self.assertEqual([page["offset"] for page in pages], [0, 1, 2])
        where = pages[0]["where"]
        self.assertEqual(where["contributions"]["author_id"]["_eq"], 3)
        self.assertEqual(where["release_date"]["_gt"], timezone.localdate().isoformat())

    @override_settings(PER_PAGE=1)
    def test_catalog(self):
        """Browse full catalog pages and show only this reader's tracking."""
        item = fakes.make_item("book", "12127", source=Sources.HARDCOVER)
        Book.objects.create(user=self.user, item=item, status=Status.PLANNING)
        self.api.return_value = {
            "data": {
                "profile": {"name": "Brent Weeks"},
                "books": [self.row, {**self.row, "id": 42, "title": "Another"}],
            }
        }
        page = self.client.get(self.author)
        self.assertContains(page, "Backlog")
        self.assertContains(page, self.series)
        self.assertContains(page, "?page=2")
        self.assertNotContains(page, "Another")
        self.client.force_login(self.other)
        self.assertNotContains(self.client.get(self.author), "Backlog")
        self.api.return_value = {
            "data": {
                "profile": {"name": "Lightbringer"},
                "book_series": [{"position": 3.5, "book": self.row}],
            }
        }
        page = self.client.get(self.series)
        self.assertContains(page, "#3.5")
        self.assertContains(page, self.author)

    def test_follow_and_unfollow(self):
        """Two follows should surface one book, without silently tracking it."""
        for url in (self.author, self.series):
            self.api.side_effect = [
                {
                    "data": {
                        "profile": {"name": "Writer"},
                        "books": [],
                        "book_series": [],
                    }
                },
                {"data": {"books": [self.row]}},
            ]
            self.assertEqual(
                self.client.post(url + "/follow", {"action": "follow"}).status_code, 302
            )
        self.assertEqual(BookFollow.objects.count(), 2)
        self.assertFalse(Book.objects.exists())
        self.assertFalse(Item.objects.exists())
        self.assertContains(self.client.get("/"), "The Broken Eye", count=1)
        for layout in ["table", "grid"]:
            page = self.client.get(
                self.library, {"view": "Coming soon", "layout": layout}
            )
            self.assertContains(page, "The Broken Eye", count=1)
            self.assertContains(page, "Following")
        filtered = self.client.get(
            self.library, {"view": "Coming soon", "search": "Missing"}
        )
        self.assertEqual(filtered.context["states"][-1][-1], 0)
        self.assertNotContains(self.client.get(self.library), "The Broken Eye")
        pick = self.client.get(
            reverse("random_pick", args=["book"]), {"view": "Coming soon"}
        )
        self.assertIn("/hardcover/book/12127/", pick.url)
        self.assertFalse(Book.objects.exists())
        # Consume the random pick confirmation before switching readers.
        self.assertContains(
            self.client.get(self.library), "Random pick: The Broken Eye"
        )
        self.client.force_login(self.other)
        self.assertNotContains(self.client.get("/"), "The Broken Eye")
        self.client.post(self.author + "/follow", {"action": "unfollow"})
        self.assertEqual(BookFollow.objects.count(), 2)
        self.client.force_login(self.user)
        for url in [self.author, self.series]:
            self.client.post(url + "/follow", {"action": "unfollow"})
        self.assertNotContains(self.client.get("/"), "The Broken Eye")

    def test_daily_refresh(self):
        """Share provider lookups, expire old dates and survive a failed sync."""
        for reader in [self.user, self.other]:
            BookFollow.objects.create(
                user=reader, kind="series", catalog_id=5, name="Saga"
            )
        self.api.return_value = {"data": {"books": [self.row]}}
        tasks.refresh_book_follows()
        self.api.assert_called_once()
        variables = self.api.call_args.kwargs["params"]["variables"]
        self.assertEqual(variables["where"]["book_series"]["series_id"], {"_eq": 5})
        self.api.return_value = {"errors": [{"message": "Unavailable"}]}
        tasks.refresh_book_follows()
        self.assertEqual(len(folio.releases(self.user, "book")), 1)
        with patch("app.folio.timezone.localdate", return_value=self.date):
            self.assertEqual(folio.releases(self.other, "book"), [])
        item = fakes.make_item(
            "book", "12127", source=Sources.HARDCOVER, release_date=self.date
        )
        Book.objects.create(user=self.user, item=item, status=Status.PLANNING)
        self.assertEqual([r.item for r in folio.releases(self.user, "book")], [item])
        self.api.return_value = {"data": {"books": []}}
        tasks.refresh_book_follows()
        self.assertEqual(folio.releases(self.other, "book"), [])
        self.assertEqual([r.item for r in folio.releases(self.user, "book")], [item])

    def test_invalid_requests(self):
        """Reject unsupported targets and never mutate anything via a GET."""
        self.assertEqual(self.client.get("/books/invalid/3").status_code, 404)
        self.assertEqual(self.client.get(self.author + "/follow").status_code, 405)
        self.assertEqual(self.client.post(self.author + "/follow").status_code, 400)
        self.api.assert_not_called()
