"""Mobile and desktop regression coverage for the default library interface."""

from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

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

    @patch("app.providers.services.search")
    def test_live_search(self, search):
        """Preview, switch sources and open matches on both sides of the breakpoint."""

        def matches(kind, query, page, source):
            return {
                "page": page,
                "total_pages": 1,
                "total_results": 2,
                "results": [
                    {
                        "media_type": kind,
                        "media_id": str(i),
                        "source": source,
                        "title": f"{query} {i}",
                        "author": "F. Scott Fitzgerald",
                        "year": 1925,
                        "image": "https://example.com/book.jpg",
                    }
                    for i in [1, 2]
                ],
            }

        search.side_effect = matches
        page = self.open_page()
        page.set_viewport_size({"width": 1280, "height": 900})
        page.goto(f"{self.live_server_url}/reader/book")
        page.keyboard.press("/")
        dialog = page.locator("#site-search")
        field = dialog.get_by_role("combobox", name="Search titles")
        hits = dialog.get_by_role("listbox").get_by_role("option")
        preview = dialog.locator(".finder-preview")
        expect(field).to_be_focused()
        expect(hits.first).to_contain_text("Dune")
        field.fill("Gatsby")
        expect(hits.first).to_contain_text("Gatsby 1")
        expect(hits.first).to_contain_text("F. Scott Fitzgerald")
        expect(preview).to_contain_text("Book · 1925")
        hits.nth(1).hover()
        expect(preview).to_contain_text("Gatsby 2")
        dialog.get_by_role("button", name="Movies").click()
        expect(hits.first).to_have_attribute("href", "/details/tmdb/movie/1/gatsby-1")
        dialog.get_by_role("button", name="Books").click()
        dialog.locator("select[name=source]:enabled").select_option("openlibrary")
        expect(hits.first).to_have_attribute(
            "href", "/details/openlibrary/book/1/gatsby-1"
        )
        field.press("Enter")
        page.wait_for_url("**/search?*")
        self.assertEqual(
            parse_qs(urlsplit(page.url).query),
            {"q": ["Gatsby"], "media_type": ["book"], "source": ["openlibrary"]},
        )
        page.set_viewport_size({"width": 390, "height": 844})
        page.get_by_role("button", name="Search Yamtrack").click()
        expect(preview).to_be_hidden()
        expect(dialog.locator("select[name=source]:enabled")).to_have_value(
            "openlibrary"
        )
        expect(hits.first).to_contain_text("Gatsby 1")
        dialog.get_by_label("Media type", exact=True).select_option("game")
        expect(hits.first).to_have_attribute("href", "/details/igdb/game/1/gatsby-1")
        dialog.get_by_label("Clear search").click()
        expect(field).to_have_value("")
        field.press("Escape")
        expect(dialog).to_be_hidden()
        page.get_by_role("button", name="Search Yamtrack").click()
        field.fill("Hades")
        expect(hits.first).to_contain_text("Hades 1")
        page.route("**/details/**", lambda route: route.fulfill(body="Opened"))
        field.press("ArrowDown")
        field.press("Enter")
        page.wait_for_url("**/details/igdb/game/2/hades-2")
        self.assertEqual(self.errors, [])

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
