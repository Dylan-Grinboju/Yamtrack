"""Mobile and desktop regression coverage for the default library interface."""

from unittest.mock import patch

from django.contrib.staticfiles.testing import StaticLiveServerTestCase
from django.test import override_settings
from django.urls import reverse
from django.utils import timezone
from playwright.sync_api import expect, sync_playwright

from app.models import Book, Item, Status
from app.tests import fakes
from events.models import Event
from lists.models import CustomList
from users.models import User


@override_settings(SESSION_COOKIE_SECURE=False)
class FolioBrowserTests(StaticLiveServerTestCase):
    """Drive the real page including HTMX, the rating picker and the scroll rail."""

    def setUp(self):
        """Create local fixtures before Playwright starts its event loop."""
        self.enterContext(patch.object(Item, "fetch_releases"))
        user = User.objects.create_user("reader")
        self.client.force_login(user)
        self.book = Book.objects.create(
            user=user,
            item=fakes.make_item("book", "1", title="Dune"),
            status=Status.PLANNING,
        )
        self.collection = CustomList.objects.create(owner=user, name="Book club")

    def open_page(self):
        """Start an authenticated browser with the test client's session."""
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
        return self.page

    @patch("lists.views.services.search")
    def test_list_search_contrast(self, search):
        """Check the rendered caption against its nearest opaque background."""
        search.return_value = {
            "results": [
                {
                    "media_id": 140,
                    "source": "tmdb",
                    "media_type": "tv",
                    "title": "The Expanse: One Ship",
                    "image": "https://example.com/poster.jpg",
                }
            ]
        }
        page = self.open_page()
        page.set_viewport_size({"width": 1280, "height": 900})
        page.goto(
            self.live_server_url + reverse("list_detail", args=[self.collection.pk])
        )
        page.get_by_role("button", name="Add items").first.click()
        page.locator("#add-items-form input[type=search]").fill("the expanse")
        caption = page.locator("#add-items-results").get_by_text(
            "The Expanse: One Ship"
        )
        expect(caption).to_be_visible()
        for width in (1280, 390):
            page.set_viewport_size({"width": width, "height": 900})
            ratio = caption.evaluate("""el => {
                function luminance(rgb) {
                    const [r, g, b] = rgb.match(/[0-9]+/g).map(n => n / 255)
                        .map(c => c <= .04045
                            ? c / 12.92 : ((c + .055) / 1.055) ** 2.4);
                    return .2126 * r + .7152 * g + .0722 * b;
                }
                const ink = luminance(getComputedStyle(el).color);
                while (getComputedStyle(el).backgroundColor === 'rgba(0, 0, 0, 0)')
                    el = el.parentElement;
                const bg = luminance(getComputedStyle(el).backgroundColor);
                return (Math.max(ink, bg) + .05) / (Math.min(ink, bg) + .05);
            }""")
            self.assertGreaterEqual(ratio, 4.5, f"Caption contrast at {width}px")

    def test_drag_premieres(self):
        """Dragging scrolls the row without opening a show or marking it watched."""
        fakes.patch_metadata(self)
        for number in range(6):
            season = fakes.make_season(self.book.user, str(100 + number))
            Event.objects.create(
                item=season.item, content_number=1, datetime=timezone.now()
            )
        page = self.open_page()
        page.set_viewport_size({"width": 1280, "height": 900})
        page.goto(self.live_server_url)
        row = page.locator(".f-posters")
        posters = row.locator("img")
        expect(posters).to_have_count(6)
        expect(posters.first).to_have_css("cursor", "grab")
        # Observe actual clicks without contacting a metadata provider.
        row.evaluate("""el => {
            el.addEventListener('click', event => {
                event.preventDefault();
                el.dataset.clicked = event.target.closest('a,button').tagName;
            });
        }""")

        def drag(target, distance):
            rect = target.bounding_box()
            x = rect["x"] + rect["width"] / 2
            y = rect["y"] + rect["height"] / 2
            page.mouse.move(x, y)
            page.mouse.down()
            page.mouse.move(x + distance, y, steps=10)
            page.mouse.up()

        drag(posters.nth(1), -190)
        self.assertAlmostEqual(row.evaluate("el => el.scrollLeft"), 190, delta=1)
        button = row.locator("button").nth(1)
        drag(button, 240)
        self.assertEqual(row.evaluate("el => el.scrollLeft"), 0)
        self.assertIsNone(row.get_attribute("data-clicked"))
        button.click()
        expect(row).to_have_attribute("data-clicked", "BUTTON")
        drag(posters.first, 2)
        expect(row).to_have_attribute("data-clicked", "A")
        self.assertEqual(self.errors, [])

    def test_library_flows(self):
        """Scroll to DNF, rate, save to a list and start a book."""
        page = self.open_page()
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
