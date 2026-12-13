"""Mobile and desktop regression coverage for the default library interface."""

from datetime import timedelta
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

from django.contrib.staticfiles.testing import StaticLiveServerTestCase
from django.test import override_settings
from django.urls import reverse
from django.utils import timezone
from playwright.sync_api import expect, sync_playwright

from app.models import Book, Item, ReadingPick, Sources, Status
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
        # Record even short transitions without sleeping or racing their finish.
        self.page.add_init_script("""
            window.motion = [];
            const animate = Element.prototype.animate;
            Element.prototype.animate = function(frames, options) {
                const animation = animate.call(this, frames, options);
                motion.push({target: this, frames});
                if (this.closest('[data-star]')) {
                    sessionStorage.stars = Number(sessionStorage.stars || 0) + 1;
                }
                return animation;
            };
        """)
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
        self.assertTrue(
            page.evaluate("motion.some(m => m.target.matches('.finder-preview img'))")
        )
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
        self.assertTrue(
            page.evaluate("motion.some(m => m.target.matches('.finder-hit'))")
        )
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

    def test_home_and_library_navigation(self):
        """Keep the document, play Home once, and move grid actions with the art."""
        page = self.open_page()
        page.goto(self.live_server_url)
        path = page.locator(".f-cascade-title path")
        self.assertTrue(path.evaluate("el => motion.some(m => m.target === el)"))
        path.evaluate("el => el.getAnimations().forEach(a => a.finish())")
        expect(path).to_have_css("opacity", "0")
        page.evaluate("window.motion = []; window.firstDocument = true")
        nav = page.locator(".f-mast nav")
        nav.get_by_text("Books").click()
        expect(page.locator(".f-books")).to_be_visible()
        self.assertTrue(page.evaluate("window.firstDocument"))
        self.assertEqual(page.evaluate("motion.length"), 0)
        page.get_by_label("List view").click()
        expect(page.locator(".f-rows .f-bits .f-save")).to_be_visible()
        page.get_by_label("Grid view").click()
        art = page.locator(".f-grid .f-art")
        expect(art.locator(".f-save")).to_be_visible()
        self.assertTrue(art.evaluate("el => motion.some(m => m.target === el)"))
        art.locator(".f-save").click()
        expect(page.locator("#folio-lists")).to_be_visible()
        page.keyboard.press("Escape")
        page.evaluate("window.motion = []")
        nav.get_by_text("Home").click()
        expect(page.locator(".f-home")).to_be_visible()
        self.assertTrue(page.evaluate("window.firstDocument"))
        self.assertEqual(page.evaluate("motion.length"), 0)
        page.go_back()
        expect(art).to_be_visible()
        page.go_forward()
        expect(page.locator(".f-home")).to_be_visible()
        page.reload()
        self.assertEqual(page.evaluate("motion.length"), 0)
        expect(path).to_have_css("opacity", "0")
        self.assertEqual(self.errors, [])

    @patch("app.providers.hardcover._graphql")
    def test_more_books_author(self, graphql):
        """Open the matching catalog straight from a name-only imported book."""
        item = self.book.item
        item.source = Sources.HARDCOVER
        item.people = [{"name": "Frank Herbert", "role": "author"}]
        item.save(update_fields=["source", "people"])
        author = {"name": "Frank Herbert", "id": 91}
        graphql.side_effect = [
            {
                "books_by_pk": {
                    "id": 1,
                    "title": "Dune",
                    "slug": "dune",
                    "contributions": [{"author": author}],
                }
            },
            {"profile": author, "books": []},
        ]
        page = self.open_page()
        page.goto(f"{self.live_server_url}/reader/book")
        row = page.locator(".f-books section").filter(has_text="More books")
        expect(row.get_by_role("link", name="Dune")).to_have_attribute(
            "href", "/details/hardcover/book/1/dune"
        )
        row.get_by_role("link", name="Frank Herbert").click()
        expect(page).to_have_url(f"{self.live_server_url}/books/author/91")
        expect(page.get_by_role("button", name="Follow author")).to_be_visible()
        self.assertEqual(self.errors, [])

    @patch("app.providers.hardcover._graphql")
    def test_book_catalog(self, graphql):
        """Follow both links, discover a release and manage follows on mobile."""
        author = {"name": "Frank Herbert", "id": 91}
        series = {"name": "Dune Chronicles", "id": 92}
        book = {
            "title": "Dune",
            "slug": "dune",
            "id": 93,
            "pages": 412,
            "release_date": "1965-08-01",
            "contributions": [{"contribution": "Author", "author": author}],
            "book_series": [{"position": 1, "series": series}],
        }
        future = {
            **book,
            "id": 94,
            "title": "An upcoming book",
            "release_date": (timezone.localdate() + timedelta(days=90)).isoformat(),
        }

        def lookup(query, **_kwargs):
            if "GetBookDetails" in query:
                return {"books_by_pk": book}
            if "AuthorBooks" in query:
                return {"profile": author, "books": [book]}
            if "SeriesBooks" in query:
                return {
                    "profile": series,
                    "book_series": [{"position": 1, "book": book}],
                }
            return {"books": [future]}

        graphql.side_effect = lookup
        page = self.open_page()
        page.goto(f"{self.live_server_url}/details/hardcover/book/93/dune")
        byline = page.locator(".book-byline")
        expect(byline).to_contain_text("Dune Chronicles #1")
        byline.get_by_text("Frank Herbert").click()
        page.get_by_role("button", name="Follow author").click()
        expect(page.get_by_role("button", name="Unfollow author")).to_be_visible()
        page.locator(".book-catalog article").get_by_text("Dune Chronicles #1").click()
        expect(page.get_by_text("Reading order")).to_be_visible()
        page.get_by_role("button", name="Follow series").click()
        expect(page.get_by_role("button", name="Unfollow series")).to_be_visible()
        page.get_by_role("link", name="Coming soon").click()
        expect(page.locator(".f-entry")).to_have_count(1)
        expect(page.locator(".f-entry")).to_contain_text("An upcoming book")
        page.locator(".f-follows summary").click()
        page.get_by_role("button", name="Unfollow Frank Herbert").click()
        expect(page.locator(".f-follows summary")).to_contain_text("Following · 1")
        page.locator(".f-mast nav").get_by_text("Home").click()
        expect(page.locator(".f-soon")).to_contain_text("An upcoming book")
        self.assertEqual(self.errors, [])

    def test_list_and_drawer_colors(self):
        """Keep captions light over shaded artwork and menu links dark on hover."""
        self.collection.description = "Reading together"
        self.collection.save()
        page = self.open_page()
        page.set_viewport_size({"width": 1280, "height": 900})
        page.goto(self.live_server_url + reverse("lists"))
        for selector in (".list-caption h3", ".list-caption p", ".list-avatar"):
            expect(page.locator(selector)).to_have_css("color", "rgb(255, 255, 255)")
        self.assertIn(
            "linear-gradient",
            page.locator(".list-shade").evaluate(
                "el => getComputedStyle(el).backgroundImage"
            ),
        )
        page.locator(".f-avatar").click()
        link = page.locator("aside").get_by_text("Create Custom")
        link.hover()
        expect(link).to_have_css("color", "rgb(86, 35, 49)")
        self.assertEqual(self.errors, [])

    def test_mobile_list_controls(self):
        """Keep the mobile bar tappable and each menu inside the viewport."""
        self.collection.items.add(self.book.item)
        self.book.start_date = timezone.now()
        self.book.save()
        page = self.open_page()
        page.goto(
            self.live_server_url + reverse("list_detail", args=[self.collection.pk])
        )
        expect(page.locator('main [class~="bg-gray-900/90"] span').first).to_have_css(
            "color", "rgb(255, 255, 255)"
        )
        for width in (320, 390):
            page.set_viewport_size({"width": width, "height": 844})
            games = page.locator(".f-mast nav").get_by_role("link", name="Games")
            games.click(trial=True)
            for control in page.locator(".list-filters > div").all():
                button = control.locator("button").first
                button.click()
                expect(control.locator(".absolute")).to_be_in_viewport(ratio=1)
                button.click()
            self.assertLessEqual(
                page.evaluate("document.documentElement.scrollWidth"), width
            )
        self.assertEqual(self.errors, [])

    @patch("users.views.tmdb.watch_provider_regions")
    def test_shared_controls(self, regions):
        """Check custom-theme surfaces, interactive states and responsive controls."""
        regions.return_value = [
            ("GB", "United Kingdom of Great Britain and Northern Ireland")
        ]
        page = self.open_page()
        page.goto(self.live_server_url + "/settings/preferences")
        account = page.locator("main nav").get_by_role("link", name="Account")
        account.hover()
        expect(account).to_have_css("color", "rgb(86, 35, 49)")
        region = page.locator("select[name=watch_provider_region]")
        for width in (320, 390, 820):
            page.set_viewport_size({"width": width, "height": 844})
            region.scroll_into_view_if_needed()
            expect(region).to_be_in_viewport(ratio=1)
        page.goto(self.live_server_url + "/calendar")
        expect(
            page.locator("main").get_by_role("link", name="", exact=True)
        ).to_have_count(0)
        expect(page.locator(".calendar-grid .bg-indigo-500")).to_have_css(
            "color", "rgb(255, 255, 255)"
        )
        for width in (320, 390, 640, 900):
            page.set_viewport_size({"width": width, "height": 844})
            self.assertTrue(
                page.locator(".calendar-toolbar").evaluate("""toolbar => {
                const bounds = toolbar.getBoundingClientRect();
                return [...toolbar.querySelectorAll('button, a')].every(el => {
                    const r = el.getBoundingClientRect();
                    return r.left >= bounds.left && r.right <= bounds.right;
                });
            }""")
            )
        page.goto(self.live_server_url + "/journal")
        legend = page.get_by_text("Less", exact=True).locator("..").locator("div")
        colors = legend.evaluate_all(
            "els => els.map(e => getComputedStyle(e).backgroundColor)"
        )
        self.assertEqual(len(set(colors)), 5)
        page.goto(self.live_server_url + "/statistics")
        expect(page.get_by_role("link", name="wrap-up").first).to_have_css(
            "color", "rgb(255, 255, 255)"
        )
        self.assertEqual(self.errors, [])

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
        posters.first.hover()
        self.assertEqual(
            row.locator(".f-print").first.evaluate(
                "el => getComputedStyle(el, '::after').content"
            ),
            "none",
        )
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

    def test_advance_episode(self):
        """Advance and undo on a phone, retaining controls with reduced motion."""
        fakes.patch_metadata(self)
        season = fakes.make_season(self.book.user)
        for number in (1, 2):
            Event.objects.create(
                item=season.item, content_number=number, datetime=timezone.now()
            )
        page = self.open_page()
        page.goto(self.live_server_url)
        self.assertTrue(
            page.evaluate("motion.some(m => m.target.matches('.f-cascade-title path'))")
        )
        page.locator(".f-posters .f-check").click()
        expect(page.locator(".f-episodes")).to_contain_text("S01 E02")
        expect(page.locator("[data-undo]")).to_contain_text("S01 E01")
        self.assertTrue(
            page.evaluate("motion.some(m => m.target.matches('.f-outgoing'))")
        )
        page.emulate_media(reduced_motion="reduce")
        page.get_by_role("button", name="Undo").click()
        expect(page.locator(".f-posters")).to_contain_text("S01 E01")
        page.reload()
        page.locator(".f-posters .f-check").click()
        expect(page.locator(".f-episodes")).to_contain_text("S01 E02")
        self.assertEqual(page.evaluate("motion.length"), 0)
        self.assertEqual(self.errors, [])

    @patch("app.providers.services.get_media_metadata")
    def test_cover_to_details(self, metadata):
        """A poster expands from the tapped cover once, even across a full load."""
        movie = fakes.make_movie(
            self.book.user, item_fields={"title": "Arrival"}, status=Status.PLANNING
        )
        metadata.return_value = {
            "media_id": movie.item.media_id,
            "media_type": "movie",
            "source": "tmdb",
            "title": movie.item.title,
            "image": movie.item.image,
        }
        page = self.open_page()
        page.route(
            "**/example.com/**",
            lambda route: route.fulfill(
                content_type="image/svg+xml",
                body='<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 2 3"/>',
            ),
        )
        page.goto(f"{self.live_server_url}/reader/movie?status=All")
        page.locator(".f-cover").click()
        expect(page.locator("[data-detail-cover]")).to_be_visible()
        page.wait_for_function("""motion.some(m =>
            m.target.matches('[data-detail-cover]') &&
            m.frames[0].transform?.includes('scale(')
        )""")
        self.assertIsNone(page.evaluate("sessionStorage.getItem('folio:cover')"))
        self.assertEqual(self.errors, [])

    def test_finish_book(self):
        """Celebrate completion and offer the first pick without starting it."""
        fakes.patch_metadata(self)
        self.book.status = Status.IN_PROGRESS
        self.book.start_date = timezone.now() - timedelta(days=8)
        self.book.save()
        following = Book.objects.create(
            user=self.book.user,
            item=fakes.make_item("book", "2", title="Piranesi"),
            status=Status.PLANNING,
        )
        ReadingPick.objects.create(book=following)
        page = self.open_page()
        page.goto(self.live_server_url)
        page.get_by_role("button", name="Mark finished").click()
        toast = page.locator("#messages-list .f-finished")
        expect(toast).to_contain_text("Finished Dune")
        expect(toast).to_contain_text("8 days")
        expect(page.locator(".f-reading")).to_contain_text("Choose a book")
        self.assertTrue(page.evaluate("motion.some(m => m.target.matches('.f-fleck'))"))
        toast.get_by_role("link", name="Next to read Piranesi").click()
        expect(page.locator(".f-states [aria-current]")).to_contain_text("Next to read")
        expect(page.locator(".f-entry")).to_contain_text("Piranesi")
        expect(page.get_by_role("button", name="Start", exact=True)).to_be_visible()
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
        expect(rail.locator(".f-slide-in")).to_contain_text("DNF")
        page.go_back()
        expect(rail.locator("[aria-current]")).to_contain_text("All")
        page.get_by_label("More states").click()
        expect(last).to_be_in_viewport()
        rail.get_by_text("All", exact=False).click()
        page.get_by_label("Rate Dune").click()
        page.get_by_label("8 out of 10", exact=True).click()
        expect(page.get_by_label("Rate Dune")).to_contain_text("8")
        self.assertEqual(page.evaluate("sessionStorage.stars"), "8")
        page.get_by_label("Edit lists for Dune").click()
        page.get_by_label("Book club").check()
        page.get_by_role("button", name="Save changes").click()
        expect(page.get_by_label("Edit lists for Dune")).to_have_attribute(
            "aria-pressed", "true"
        )
        expect(page.locator("[data-saved-item]")).to_have_attribute(
            "data-saved-list", str(self.collection.pk)
        )
        self.assertTrue(
            page.evaluate("motion.some(m => m.target.matches('.f-flight'))")
        )
        page.get_by_role("button", name="Custom lists").click()
        page.locator("#folio-collections").get_by_text("Book club").click()
        expect(page.locator(".f-list-name")).to_have_text("Book club")
        expect(page.locator(".f-entry")).to_contain_text("Dune")
        page.go_back()
        expect(page.locator(".f-list-name")).to_have_count(0)
        expect(page.locator("dialog[open]")).to_have_count(0)
        expect(page.locator(".f-flight")).to_have_count(0)
        page.locator(".f-entry .f-status").click()
        page.locator("#folio-status").get_by_text("Next to read").click()
        page.get_by_role("button", name="Start", exact=True).click()
        page.set_viewport_size({"width": 1280, "height": 900})
        page.locator(".f-mast nav").get_by_text("Home").click()
        expect(page.locator(".f-reading")).to_contain_text("Dune")
        page.locator(".f-avatar").click()
        expect(page.locator("aside")).to_be_visible()
        self.assertEqual(self.errors, [])
