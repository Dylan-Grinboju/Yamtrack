"""Hidden Alpine overlays, menus and dialogs stay hidden until Alpine starts."""

from unittest.mock import patch

from django.contrib.staticfiles.testing import StaticLiveServerTestCase
from django.test import override_settings
from playwright.sync_api import sync_playwright

from app.models import Book, Item, Status
from app.tests import fakes
from lists.models import CustomList
from users.models import User

ALPINE = "**/alpinejs-*.js*"

# Mark every x-show element that is rendered before Alpine runs.
MARK_VISIBLE = """() => {
    const shown = el => el.checkVisibility({visibilityProperty: true});
    let count = 0;
    for (const el of document.querySelectorAll('[x-show]')) {
        if (shown(el)) { el.setAttribute('data-shown-early', ''); count++; }
    }
    return count;
}"""

# Elements rendered early that Alpine then hides are a pre-Alpine flash.
FLASHED = """() => Array.from(document.querySelectorAll('[data-shown-early]'))
    .filter(el => !el.checkVisibility())
    .map(el => el.outerHTML.slice(0, 120))"""


@override_settings(SESSION_COOKIE_SECURE=False)
class AlpineCloakBrowserTests(StaticLiveServerTestCase):
    """Hold the Alpine script, look at the page, then release it."""

    def setUp(self):
        """Create a list of books, one with details metadata."""
        self.enterContext(patch.object(Item, "fetch_releases"))
        metadata = fakes.patch_metadata(self)
        metadata.side_effect = None
        metadata.return_value = {
            "media_id": "1",
            "media_type": "book",
            "source": "tmdb",
            "title": "Dune",
            "image": fakes.IMAGE,
            "genres": ["Science Fiction"],
            "max_progress": 500,
            "details": {},
        }
        user = User.objects.create_user("reader")
        self.client.force_login(user)
        self.collection = CustomList.objects.create(owner=user, name="Book club")
        for i in range(6):
            item = fakes.make_item("book", str(i + 1), title=f"Book {i}")
            Book.objects.create(
                user=user,
                item=item,
                status=Status.IN_PROGRESS if i == 0 else Status.PLANNING,
            )
            self.collection.items.add(item)

    def open_page(self):
        """Start an authenticated browser with the test client's session."""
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
                },
            ],
        )
        page.route("**/example.com/**", lambda route: route.abort())
        self.errors = []
        page.on("pageerror", lambda error: self.errors.append(str(error)))
        return page

    def test_hidden_alpine_elements_do_not_flash_while_script_is_delayed(self):
        """No full-screen overlay or menu is drawn before Alpine hides it."""
        page = self.open_page()
        paths = [
            "/details/tmdb/book/1/dune",
            f"/list/{self.collection.pk}",
            "/reader/book?status=All&layout=grid&detailed=1",
            "/reader/book?status=All&layout=table&detailed=1",
            "/reader/book?status=All",
            "/lists",
            "/",
            "/settings/account",
            "/settings/import",
            "/settings/notifications",
            "/statistics",
            "/journal",
            "/create",
        ]
        held = []

        def hold(route):
            held.append(route)

        for path in paths:
            with self.subTest(path=path):
                held.clear()
                page.route(ALPINE, hold)
                page.goto(self.live_server_url + path, wait_until="commit")
                page.wait_for_function("document.readyState === 'interactive'")
                page.wait_for_timeout(100)
                self.assertTrue(held, "Alpine was not requested")
                self.assertFalse(page.evaluate("'Alpine' in window"))
                self.assertEqual(page.locator("main .fixed.inset-0:visible").count(), 0)
                page.evaluate(MARK_VISIBLE)

                for route in held:
                    route.continue_()
                page.unroute(ALPINE)
                page.wait_for_function("window.Alpine !== undefined")
                page.wait_for_load_state("load")
                page.wait_for_timeout(200)
                self.assertEqual(page.evaluate(FLASHED), [])
                self.assertEqual(page.locator("main .fixed.inset-0:visible").count(), 0)
        self.assertEqual(self.errors, [])

    def test_cloaked_dialogs_still_open_after_alpine_starts(self):
        """x-cloak is removed so the card dialogs still open with x-show."""
        page = self.open_page()
        page.goto(f"{self.live_server_url}/list/{self.collection.pk}")
        page.wait_for_function("window.Alpine !== undefined")
        self.assertEqual(page.locator("[x-cloak]").count(), 0)
        dialog = page.locator("[x-show='listsOpen']").first
        dialog.wait_for(state="hidden")
        dialog.evaluate("el => { Alpine.$data(el).listsOpen = true }")
        dialog.wait_for(state="visible")
        page.keyboard.press("Escape")
        dialog.wait_for(state="hidden")
        self.assertEqual(self.errors, [])
