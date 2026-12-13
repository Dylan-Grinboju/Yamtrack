"""Folio saves keep the reader's page, history and fresh snapshots."""

import json
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

from django.contrib.staticfiles.testing import StaticLiveServerTestCase
from django.test import RequestFactory, SimpleTestCase, TestCase, override_settings
from django.urls import reverse
from django.utils import timezone
from playwright.sync_api import expect, sync_playwright

from app.helpers import redirect_back
from app.models import Book, Item, Status
from app.tests import fakes
from events.models import Event
from lists.models import CustomList
from users.models import User


class RedirectBackPageTests(SimpleTestCase):
    """Only Folio actions opt in to keeping a numbered page."""

    def location(self, query):
        """Return the HX-Location path for a save with this query string."""
        request = RequestFactory().post(f"/save?{query}", HTTP_HX_REQUEST="true")
        return json.loads(redirect_back(request)["HX-Location"])["path"]

    def test_keeps_page_for_folio(self):
        """A Folio action returns to the page the reader was on."""
        path = self.location("next=/reader/book%3Fstatus%3DAll%26page%3D2&keep_page=1")
        self.assertEqual(
            parse_qs(urlsplit(path).query), {"status": ["All"], "page": ["2"]}
        )

    def test_classic_still_drops_page(self):
        """Infinite scroll pages keep returning to the start of the list."""
        path = self.location("next=/reader/book%3Fstatus%3DAll%26page%3D2")
        self.assertEqual(parse_qs(urlsplit(path).query), {"status": ["All"]})


class FolioStatusPageTests(TestCase):
    """The paginator, not the redirect, handles a page that became empty."""

    def setUp(self):
        """Create one more book than fits on a page."""
        self.user = User.objects.create_user("reader")
        self.client.force_login(self.user)
        self.books = [
            Book.objects.create(
                user=self.user,
                item=fakes.make_item("book", str(i), title=f"Book {i:02}"),
                status=Status.PLANNING,
            )
            for i in range(33)
        ]

    def test_status_change_keeps_page(self):
        """Starting a book on page 2 returns to page 2."""
        book = self.books[0]
        url = reverse("folio_status", args=["book", book.pk])
        response = self.client.post(
            f"{url}?next=/reader/book%3Fstatus%3DPlanning%26page%3D2&keep_page=1",
            {"status": Status.IN_PROGRESS},
            HTTP_HX_REQUEST="true",
        )
        path = json.loads(response["HX-Location"])["path"]
        self.assertEqual(parse_qs(urlsplit(path).query)["page"], ["2"])
        # Page 2 now holds nothing, but the library falls back to the last page.
        page = self.client.get(path)
        self.assertEqual(page.status_code, 200)
        self.assertEqual(page.context["media_list"].number, 1)


@override_settings(SESSION_COOKIE_SECURE=False)
class FolioNavigationBrowserTests(StaticLiveServerTestCase):
    """Drive real HTMX saves and history in Chromium."""

    def setUp(self):
        """Create local fixtures before Playwright starts its event loop."""
        self.enterContext(patch.object(Item, "fetch_releases"))
        self.user = User.objects.create_user("reader")
        self.client.force_login(self.user)

    def open_page(self):
        """Start an authenticated phone-sized browser."""
        playwright = self.enterContext(sync_playwright())
        browser = playwright.chromium.launch()
        self.addCleanup(browser.close)
        page = browser.new_page(viewport={"width": 390, "height": 844})
        page.set_default_timeout(5000)
        page.context.add_cookies(
            [
                {
                    "name": "sessionid",
                    "value": self.client.cookies["sessionid"].value,
                    "url": self.live_server_url,
                }
            ]
        )
        page.route("**/example.com/**", lambda route: route.abort())
        self.errors = []
        page.on("pageerror", lambda error: self.errors.append(str(error)))
        return page

    def show(self):
        """Track a show with two aired episodes, so Home offers S01 E01."""
        fakes.patch_metadata(self)
        season = fakes.make_season(self.user)
        for number in (1, 2):
            Event.objects.create(
                item=season.item, content_number=number, datetime=timezone.now()
            )
        return season

    def test_action_keeps_page_without_history_entry(self):
        """A status change on page 2 refreshes the page in place."""
        for i in range(40):
            Book.objects.create(
                user=self.user,
                item=fakes.make_item("book", str(i), title=f"Book {i:02}"),
                status=Status.PLANNING,
            )
        page = self.open_page()
        page.goto(f"{self.live_server_url}/reader/book?status=All&page=2")
        expect(page.locator(".f-pages")).to_contain_text("Page 2 of 2")
        length = page.evaluate("history.length")
        page.evaluate("window.sameDocument = true")
        page.locator(".f-entry .f-status").first.click()
        page.locator("#folio-status").get_by_text("Next to read").click()
        expect(page.locator(".f-entry .f-status").first).to_contain_text("Next to read")
        expect(page.locator(".f-pages")).to_contain_text("Page 2 of 2")
        self.assertEqual(parse_qs(urlsplit(page.url).query)["page"], ["2"])
        self.assertEqual(page.evaluate("history.length"), length)
        self.assertTrue(page.evaluate("window.sameDocument"))
        page.locator(".f-entry .f-status").first.click()
        page.locator("#folio-status [data-editor]").click()
        editor = page.locator("#folio-editor form")
        expect(editor).to_be_visible()
        save = parse_qs(urlsplit(editor.get_attribute("hx-post")).query)
        self.assertEqual(save["keep_page"], ["1"])
        self.assertEqual(save["next"], ["/reader/book?status=All&page=2"])
        self.assertEqual(self.errors, [])

    def test_late_save_does_not_pull_reader_back(self):
        """A watch that finishes after leaving Home keeps the reader on Books."""
        self.show()
        Book.objects.create(
            user=self.user,
            item=fakes.make_item("book", "1", title="Dune"),
            status=Status.PLANNING,
        )
        page = self.open_page()
        held = []

        def hold(route):
            held.append(route)

        page.route("**/folio/watched/**", hold)
        page.goto(self.live_server_url)
        with page.expect_request("**/folio/watched/**"):
            page.locator(".f-posters .f-check").click()
        self.assertEqual(len(held), 1)
        page.locator(".f-mast nav").get_by_text("Books").click()
        expect(page.locator(".f-books")).to_be_visible()
        with page.expect_response("**/folio/watched/**") as saved:
            held[0].continue_()
        self.assertEqual(saved.value.status, 204)
        page.wait_for_load_state("networkidle")
        expect(page.locator(".f-books")).to_be_visible()
        self.assertIn("/reader/book", page.url)
        # The write was kept: Home now offers the following episode.
        page.locator(".f-mast nav").get_by_text("Home").click()
        expect(page.locator(".f-episodes")).to_contain_text("S01 E02")
        self.assertEqual(self.errors, [])

    def test_navigation_during_refresh(self):
        """Hold the refresh after the POST itself has already succeeded."""
        self.show()
        page = self.open_page()
        page.goto(self.live_server_url)
        held = []

        def hold_refresh(route):
            held.append(route)

        page.route(self.live_server_url + "/", hold_refresh)
        with page.expect_request(self.live_server_url + "/"):
            page.locator(".f-posters .f-check").click()
        page.locator(".f-mast nav").get_by_text("Books").click()
        expect(page.locator(".f-books")).to_be_visible()
        held[0].continue_()
        page.wait_for_load_state("networkidle")
        expect(page.locator(".f-books")).to_be_visible()
        self.assertEqual(self.errors, [])

    def test_back_after_save_shows_fresh_home(self):
        """Home -> TV -> watch -> Back shows the next episode on Home at once."""
        self.show()
        page = self.open_page()
        page.goto(self.live_server_url)
        expect(page.locator(".f-posters")).to_contain_text("S01 E01")
        page.locator(".f-mast nav").get_by_text("TV").click()
        page.wait_for_url("**/reader/tv**")
        length = page.evaluate("history.length")
        page.locator(".f-entry .f-check").click()
        expect(page.locator(".f-entry[data-item]")).to_contain_text("S01 E02")
        self.assertEqual(page.evaluate("history.length"), length)
        page.go_back()
        page.wait_for_url(f"{self.live_server_url}/")
        expect(page.locator(".f-home")).to_be_visible()
        expect(page.locator(".f-episodes")).to_contain_text("S01 E02")
        self.assertEqual(self.errors, [])

    def test_saved_list_tick_only_follows_input(self):
        """Opening or filtering the dialog does not replay the checkmark."""
        book = Book.objects.create(
            user=self.user,
            item=fakes.make_item("book", "1", title="Dune"),
            status=Status.PLANNING,
        )
        CustomList.objects.create(owner=self.user, name="Book club").items.add(
            book.item
        )
        page = self.open_page()
        page.goto(f"{self.live_server_url}/reader/book?status=All")
        page.get_by_label("Edit lists for Dune").click()
        box = page.get_by_label("Book club")
        expect(box).to_be_checked()
        ticks = (
            "el => el.getAnimations()"
            ".filter(a => a.animationName === 'folio-tick').length"
        )
        self.assertEqual(box.evaluate(ticks), 0)
        finder = page.get_by_label("Find a list")
        finder.fill("zzz")
        expect(box).to_be_hidden()
        finder.fill("")
        expect(box).to_be_visible()
        self.assertEqual(box.evaluate(ticks), 0)
        box.uncheck()
        self.assertEqual(box.evaluate(ticks), 0)
        box.check()
        self.assertEqual(box.evaluate(ticks), 1)
        page.emulate_media(reduced_motion="reduce")
        box.uncheck()
        box.check()
        self.assertEqual(box.evaluate(ticks), 0)
        self.assertEqual(self.errors, [])
