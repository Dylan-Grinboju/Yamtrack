from datetime import UTC, date, datetime

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse

from app import insights
from app import statistics as stats
from app.models import Anime, Game, MediaTypes, Status
from app.tests import fakes

YEAR = 2025


def day(month, number, hour=12):
    """Return an aware datetime in the test year."""
    return datetime(YEAR, month, number, hour, tzinfo=UTC)


class InsightsTestCase(TestCase):
    """A user with a year of films, a binged season, an anime and a game."""

    def setUp(self):
        """Create the library."""
        self.credentials = {"username": "test", "password": "12345"}
        self.user = get_user_model().objects.create_user(**self.credentials)
        self.client.login(**self.credentials)
        fakes.patch_metadata(self, episodes=6, runtime=30)

        nolan = {"name": "Christopher Nolan", "role": "director", "id": 525}
        self.inception = fakes.make_movie(
            self.user,
            "27205",
            item_fields={
                "title": "Inception",
                "genres": ["Action", "Science Fiction"],
                "release_date": date(2010, 7, 15),
                "runtime_minutes": 150,
                "studios": ["Legendary Pictures", "Syncopy"],
                "people": [nolan, {"name": "Elliot Page", "role": "actor"}],
            },
            score=10,
            end_date=day(2, 14),
        )
        self.interstellar = fakes.make_movie(
            self.user,
            "157336",
            item_fields={
                "title": "Interstellar",
                "genres": ["Drama", "Science Fiction"],
                "release_date": date(2014, 11, 4),
                "runtime_minutes": 170,
                "studios": ["Legendary Pictures"],
                "people": [nolan],
            },
            score=8,
            end_date=day(2, 20),
        )
        self.matrix = fakes.make_movie(
            self.user,
            "603",
            item_fields={
                "title": "The Matrix",
                "genres": ["Action", "Science Fiction"],
                "release_date": date(1999, 3, 31),
                "runtime_minutes": 136,
            },
            score=9,
            end_date=day(1, 10),
        )
        self.planned = fakes.make_movie(
            self.user,
            "550",
            item_fields={"title": "Fight Club", "genres": ["Drama"]},
            status=Status.PLANNING.value,
        )

        self.season = fakes.make_season(self.user, runtime_minutes=30)
        for number in (1, 2, 3):
            self.season.watch(number, day(3, 7, 10 + number))
        self.season.watch(4, day(4, 1))
        self.season.skip(5)

        anime_item = fakes.make_item(
            MediaTypes.ANIME.value,
            "1",
            source="mal",
            title="Cowboy Bebop",
            genres=["Action"],
            runtime_minutes=24,
            studios=["Sunrise"],
        )
        Anime.objects.bulk_create(
            [
                Anime(
                    item=anime_item,
                    user=self.user,
                    status=Status.COMPLETED.value,
                    progress=10,
                    score=9,
                    end_date=day(6, 1),
                ),
            ],
        )
        game_item = fakes.make_item(
            MediaTypes.GAME.value,
            "1942",
            source="igdb",
            title="The Witcher 3",
            studios=["CD Projekt RED"],
        )
        Game.objects.bulk_create(
            [
                Game(
                    item=game_item,
                    user=self.user,
                    status=Status.IN_PROGRESS.value,
                    progress=600,
                    start_date=day(7, 1),
                ),
            ],
        )

    def collect(self, start=None, end=None):
        """Return the entries and plays of a period."""
        if start is None:
            start, end = insights.get_period(YEAR)
        user_media, _ = stats.get_user_media(self.user, start, end)
        return (
            insights.collect_entries(user_media),
            insights.collect_plays(self.user, user_media, start, end),
        )


class InsightsTests(InsightsTestCase):
    """Test the charts built from item metadata."""

    def test_watch_time(self):
        """Hours add up runtimes of movies, episodes, anime and game time."""
        _, plays = self.collect()

        watch_time = insights.get_watch_time(plays)

        hours = {entry["media_type"]: entry["hours"] for entry in watch_time["by_type"]}
        self.assertEqual(hours[MediaTypes.MOVIE.value], round((150 + 170 + 136) / 60))
        self.assertEqual(hours[MediaTypes.TV.value], 2)  # 4 watched, 1 skipped
        self.assertEqual(hours[MediaTypes.ANIME.value], 4)
        self.assertEqual(hours[MediaTypes.GAME.value], 10)
        self.assertEqual(watch_time["total_hours"], round((456 + 120 + 240 + 600) / 60))

    def test_genre_chart(self):
        """Genres are counted per title and stacked by media type."""
        entries, _ = self.collect()

        chart = insights.get_genre_chart(entries)

        self.assertEqual(chart["labels"][0], "Science Fiction")
        totals = {
            label: sum(dataset["data"][index] for dataset in chart["datasets"])
            for index, label in enumerate(chart["labels"])
        }
        self.assertEqual(totals["Science Fiction"], 3)
        self.assertEqual(totals["Action"], 3)
        types = {dataset["media_type"] for dataset in chart["datasets"]}
        # seasons are left out so a show is not counted once per season
        self.assertNotIn(MediaTypes.SEASON.value, types)

    def test_decade_chart(self):
        """Titles are grouped by the decade they were released in."""
        entries, _ = self.collect()

        chart = insights.get_decade_chart(entries)

        self.assertEqual(chart["labels"], ["1990s", "2010s"])
        self.assertEqual(chart["keys"], [1990, 2010])
        movies = next(
            dataset
            for dataset in chart["datasets"]
            if dataset["media_type"] == MediaTypes.MOVIE.value
        )
        self.assertEqual(movies["data"], [1, 2])

    def test_period_charts(self):
        """Per month and per year charts count finished titles and hours."""
        entries, plays = self.collect()
        start, end = insights.get_period(YEAR)

        charts = insights.get_period_charts(entries, plays, start, end)

        month = charts["month"]["titles"]
        self.assertEqual(len(month["labels"]), 12)
        self.assertEqual(month["keys"][1], f"{YEAR}-02")
        movies = next(
            dataset
            for dataset in month["datasets"]
            if dataset["media_type"] == MediaTypes.MOVIE.value
        )
        self.assertEqual(movies["data"][:3], [1, 2, 0])

        hours = charts["month"]["hours"]
        tv_hours = next(
            dataset
            for dataset in hours["datasets"]
            if dataset["media_type"] == MediaTypes.TV.value
        )
        self.assertEqual(tv_hours["data"][2], 1.5)
        self.assertEqual(tv_hours["data"][3], 0.5)

        self.assertEqual(charts["year"]["titles"]["labels"], [str(YEAR)])

    def test_top_lists(self):
        """Studios and people are ranked by the number of titles."""
        entries, _ = self.collect()

        lists = {entry["title"]: entry for entry in insights.get_top_lists(entries)}

        studios = lists["Studios"]["entries"]
        self.assertEqual(studios[0], {"name": "Legendary Pictures", "count": 2})
        self.assertEqual(
            lists["Developers"]["entries"],
            [{"name": "CD Projekt RED", "count": 1}],
        )
        directors = next(
            value for title, value in lists.items() if "Directors" in title
        )
        self.assertEqual(
            directors["entries"][0],
            {"name": "Christopher Nolan", "count": 2},
        )
        self.assertEqual(directors["param"], "person")

    def test_filter_entries(self):
        """Drill-down filters narrow the titles and describe themselves."""
        entries, _ = self.collect()

        matched, description = insights.filter_entries(
            entries,
            {"type": "movie", "genre": "Science Fiction", "decade": "2010", "x": "y"},
        )

        self.assertEqual(
            [entry.item.title for entry in matched],
            ["Inception", "Interstellar"],
        )
        self.assertEqual(
            description,
            [
                {"label": "Type", "value": "Movie"},
                {"label": "Genre", "value": "Science Fiction"},
                {"label": "Released in the", "value": "2010s"},
            ],
        )

        for params, expected in (
            ({"month": f"{YEAR}-02"}, ["Inception", "Interstellar"]),
            ({"person": "Elliot Page"}, ["Inception"]),
            ({"studio": "Syncopy"}, ["Inception"]),
            ({"score": "9"}, ["Cowboy Bebop", "The Matrix"]),
            ({"status": Status.PLANNING.value}, []),
        ):
            with self.subTest(params=params):
                matched, _ = insights.filter_entries(entries, params)
                self.assertEqual([entry.item.title for entry in matched], expected)

    def test_includes_seasons(self):
        """Seasons are listed for status and score charts, not title charts."""
        self.assertTrue(insights.includes_seasons({}))
        self.assertTrue(insights.includes_seasons({"status": "Completed"}))
        self.assertTrue(insights.includes_seasons({"type": "season"}))
        self.assertFalse(insights.includes_seasons({"type": "movie"}))
        self.assertFalse(insights.includes_seasons({"genre": "Drama"}))

    def test_statistics_page(self):
        """The statistics page renders the new charts and lists."""
        response = self.client.get(
            reverse("statistics"),
            {"start-date": f"{YEAR}-01-01", "end-date": f"{YEAR}-12-31"},
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Time Spent")
        self.assertContains(response, "Release Decade")
        self.assertContains(response, "Christopher Nolan")
        self.assertIn("genre_chart", response.context["insights"])

    def test_statistics_items_page(self):
        """Clicking a chart segment lists the titles behind it."""
        response = self.client.get(
            reverse("statistics_items"),
            {
                "genre": "Action",
                "type": "movie",
                "start-date": f"{YEAR}-01-01",
                "end-date": f"{YEAR}-12-31",
            },
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["total"], 2)
        self.assertContains(response, "Inception")
        self.assertContains(response, "The Matrix")
        self.assertNotContains(response, "Interstellar")


class WrapupTests(InsightsTestCase):
    """Test the year and month wrap-ups."""

    def test_year_wrapup(self):
        """The year wrap-up sums the year up."""
        wrapup = insights.get_wrapup(self.user, YEAR)

        self.assertEqual(wrapup["title"], str(YEAR))
        self.assertEqual(wrapup["titles_finished"], 4)
        self.assertEqual(wrapup["episodes_watched"], 4)
        self.assertEqual(wrapup["first"]["item"].title, "The Matrix")
        self.assertEqual(wrapup["last"]["item"].title, "Cowboy Bebop")
        self.assertEqual(wrapup["top_genres"][0]["percent"], 100)
        self.assertEqual(
            {total["media_type"]: total["count"] for total in wrapup["totals"]},
            {MediaTypes.MOVIE.value: 3, MediaTypes.ANIME.value: 1},
        )
        self.assertEqual(wrapup["average_score"], 9.0)
        self.assertEqual(
            [card["item"].title for card in wrapup["top_rated"]],
            ["Inception", "Cowboy Bebop", "The Matrix"],
        )
        self.assertFalse(wrapup["is_empty"])

    def test_best_and_worst_month(self):
        """The quietest month is the least active one that had activity."""
        wrapup = insights.get_wrapup(self.user, YEAR)

        self.assertEqual(wrapup["best"], {"label": "March", "count": 3})
        self.assertEqual(wrapup["worst"], {"label": "January", "count": 1})

    def test_longest_binge(self):
        """The binge is the most episodes of one show in a day."""
        binge = insights.get_wrapup(self.user, YEAR)["binge"]

        self.assertEqual(binge["count"], 3)
        self.assertEqual(binge["date"], date(YEAR, 3, 7))
        self.assertEqual(binge["hours"], 1.5)
        self.assertEqual(binge["item"].title, "Test Show")

    def test_month_wrapup(self):
        """A month wrap-up only looks at that month."""
        wrapup = insights.get_wrapup(self.user, YEAR, 2)

        self.assertEqual(wrapup["title"], f"February {YEAR}")
        self.assertEqual(wrapup["titles_finished"], 2)
        self.assertEqual(wrapup["episodes_watched"], 0)
        self.assertIsNone(wrapup["binge"])
        self.assertIsNone(wrapup["worst"])
        self.assertEqual(wrapup["best"]["label"], "February 14")

    def test_empty_wrapup(self):
        """A period without activity is flagged as empty."""
        wrapup = insights.get_wrapup(self.user, 2001)

        self.assertTrue(wrapup["is_empty"])
        self.assertEqual(wrapup["titles_finished"], 0)
        self.assertIsNone(wrapup["first"])
        self.assertIsNone(wrapup["best"])

    def test_share_data(self):
        """The share image gets plain numbers, genres and posters."""
        share = insights.get_share_data(insights.get_wrapup(self.user, YEAR))

        self.assertEqual(share["title"], f"{YEAR} wrap-up")
        self.assertEqual(share["filename"], f"yamtrack-wrapup-{YEAR}.png")
        self.assertEqual(
            [stat["label"] for stat in share["stats"]],
            ["finished", "hours", "episodes", "avg score"],
        )
        self.assertEqual(share["totals"], ["3 movies", "1 anime"])
        self.assertEqual(len(share["posters"]), 3)
        self.assertIn("3 episodes of Test Show", share["binge"])

    def test_wrapup_periods(self):
        """The period picker offers the years that have activity."""
        periods = insights.get_wrapup_periods(self.user, YEAR)

        self.assertEqual(periods["years"], [YEAR])
        self.assertEqual(len(periods["months"]), 12)

    def test_wrapup_pages(self):
        """Year and month pages render, impossible periods are a 404."""
        for args in ([], [YEAR], [YEAR, 3], [2001]):
            with self.subTest(args=args):
                response = self.client.get(reverse("wrapup", args=args))
                self.assertEqual(response.status_code, 200)

        response = self.client.get(reverse("wrapup", args=[YEAR]))
        self.assertContains(response, "Longest Binge")
        self.assertContains(response, "Share image")

        for args in ([YEAR, 13], [1800], [3000]):
            with self.subTest(args=args):
                response = self.client.get(reverse("wrapup", args=args))
                self.assertEqual(response.status_code, 404)
