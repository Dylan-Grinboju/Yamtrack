"""Mobile and desktop regression coverage for the default library interface."""

from unittest.mock import patch

from django.contrib.staticfiles.testing import StaticLiveServerTestCase
from django.test import override_settings
from playwright.sync_api import expect, sync_playwright

from app.models import Book, Item, Status
from app.tests import fakes
from lists.models import CustomList
from users.models import User


@override_settings(SESSION_COOKIE_SECURE=False)
class FolioBrowserTests(StaticLiveServerTestCase):
    """Drive the real page including HTMX, the rating picker and the scroll rail."""

    def setUp(self):
        """Use local fixtures and an authenticated browser."""
        self.enterContext(patch.object(Item, "fetch_releases"))
        user = User.objects.create_user("reader")
        self.client.force_login(user)
        self.book = Book.objects.create(
            user=user,
            item=fakes.make_item("book", "1", title="Dune"),
            status=Status.PLANNING,
        )
        CustomList.objects.create(owner=user, name="Book club")
        playwright = self.enterContext(sync_playwright())
        self.browser = playwright.chromium.launch()
        self.addCleanup(self.browser.close)
        self.page = self.browser.new_page(viewport={"width": 390, "height": 844})
        self.page.set_default_timeout(5000)
        self.page.context.add_cookies(
            [
                {
                    "name": "sessionid",
                    "value": self.client.cookies["sessionid"].value,
                    "url": self.live_server_url,
                }
            ]
        )
        self.page.route("**/example.com/**", lambda route: route.abort())
        self.errors = []
        self.page.on("pageerror", lambda error: self.errors.append(str(error)))

    def test_library_flows(self):
        """Scroll to DNF, rate, save to a list and start a book."""
        page = self.page
        page.goto(f"{self.live_server_url}/reader/book")
        rail = page.locator(".f-states")
        self.assertTrue(
            rail.evaluate("e => e.scrollWidth > e.clientWidth && e.clientHeight < 56")
        )
        page.get_by_label("More states").click()
        last = rail.get_by_text("DNF")
        expect(last).to_be_in_viewport()
        last.click()
        expect(rail.locator("[aria-current]")).to_contain_text("DNF")
        expect(rail.locator("[aria-current]")).to_be_in_viewport()
        rail.get_by_text("All", exact=False).click()
        page.get_by_label("Rate Dune").click()
        page.get_by_label("8 out of 10", exact=True).click()
        expect(page.get_by_label("Rate Dune")).to_contain_text("8")
        page.get_by_label("Edit lists for Dune").click()
        page.get_by_label("Book club").check()
        page.get_by_role("button", name="Save changes").click()
        expect(page.get_by_label("Edit lists for Dune")).to_have_attribute(
            "aria-pressed", "true"
        )
        page.locator(".f-entry .f-status").click()
        page.locator("#folio-status").get_by_text("Next to read").click()
        page.get_by_role("button", name="Start", exact=True).click()
        page.set_viewport_size({"width": 1280, "height": 900})
        page.locator(".f-mast nav").get_by_text("Home").click()
        expect(page.locator(".f-reading")).to_contain_text("Dune")
        page.locator(".f-avatar").click()
        expect(page.locator("aside")).to_be_visible()
        self.assertEqual(self.errors, [])
