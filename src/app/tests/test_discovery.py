from unittest.mock import MagicMock, patch

import requests
from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.test import TestCase, override_settings
from django.urls import reverse

from app import discovery, helpers
from app.models import MediaTypes, Sources, Status
from app.providers import igdb, omdb, services, tmdb
from app.tests import fakes


def chart_page(media_type, titles):
    """Return a provider chart page for the given titles."""
    results = [
        {
            "media_id": str(index),
            "source": Sources.TMDB.value,
            "media_type": media_type,
            "title": title,
            "image": fakes.IMAGE,
        }
        for index, title in enumerate(titles, start=1)
    ]
    return helpers.format_search_response(1, 20, len(results), results)


PERSON = {
    "id": 6384,
    "name": "Keanu Reeves",
    "image": fakes.IMAGE,
    "biography": "An actor.",
    "birthday": "1964-09-02",
    "deathday": None,
    "place_of_birth": "Beirut, Lebanon",
    "known_for": "Acting",
    "external_links": {"TMDB": "https://www.themoviedb.org/person/6384"},
    "credits": [
        {
            "media_id": 603,
            "source": Sources.TMDB.value,
            "media_type": MediaTypes.MOVIE.value,
            "title": "The Matrix",
            "image": fakes.IMAGE,
            "date": "1999-03-31",
            "year": "1999",
            "roles": ["Neo"],
            "votes": 25000,
            "episode_count": None,
            "kind": "cast",
        },
        {
            "media_id": 245891,
            "source": Sources.TMDB.value,
            "media_type": MediaTypes.MOVIE.value,
            "title": "John Wick",
            "image": fakes.IMAGE,
            "date": "2014-10-22",
            "year": "2014",
            "roles": ["John Wick"],
            "votes": 19000,
            "episode_count": None,
            "kind": "cast",
        },
    ],
}


class DiscoveryTestCase(TestCase):
    """A logged in user for the discovery pages."""

    def setUp(self):
        """Create a user and log in."""
        self.credentials = {"username": "test", "password": "12345"}
        self.user = get_user_model().objects.create_user(**self.credentials)
        self.client.login(**self.credentials)
        cache.clear()


class DiscoverViewTests(DiscoveryTestCase):
    """Test the trending, popular and upcoming browse page."""

    def test_charts_follow_enabled_media_types(self):
        """Only media types the user has enabled get charts."""
        charts = discovery.get_charts(self.user)
        self.assertIn(MediaTypes.MOVIE.value, charts)
        self.assertIn("trending", charts[MediaTypes.MOVIE.value])
        self.assertNotIn(MediaTypes.BOOK.value, charts)

        self.user.movie_enabled = False
        self.user.save()
        self.assertNotIn(MediaTypes.MOVIE.value, discovery.get_charts(self.user))

    @patch("app.discovery.get_chart")
    def test_discover_page(self, mock_chart):
        """The page shows a chart and marks what is already tracked."""
        mock_chart.return_value = chart_page(
            MediaTypes.MOVIE.value,
            ["Tracked Movie", "New Movie"],
        )
        fakes.make_movie(self.user, "1", status=Status.PLANNING.value)

        response = self.client.get(
            reverse("discover"),
            {"type": "movie", "category": "upcoming"},
        )

        self.assertEqual(response.status_code, 200)
        mock_chart.assert_called_once_with(MediaTypes.MOVIE.value, "upcoming", 1)
        self.assertContains(response, "New Movie")
        results = response.context["data"]["results"]
        self.assertIsNotNone(results[0]["media"])
        self.assertIsNone(results[1]["media"])

    @patch("app.discovery.get_chart")
    def test_discover_falls_back_to_valid_choices(self, mock_chart):
        """Unknown types, categories and pages fall back to the defaults."""
        mock_chart.return_value = chart_page(MediaTypes.TV.value, [])

        response = self.client.get(
            reverse("discover"),
            {"type": "podcast", "category": "nope", "page": "abc"},
        )

        self.assertEqual(response.status_code, 200)
        media_type, category, page = mock_chart.call_args.args
        self.assertIn(media_type, discovery.get_charts(self.user))
        self.assertIn(category, discovery.get_charts(self.user)[media_type])
        self.assertEqual(page, 1)

    @patch("app.providers.services.api_request")
    def test_tmdb_discover(self, mock_request):
        """A TMDB chart is formatted like search results and cached."""
        mock_request.return_value = {
            "results": [{"id": 603, "title": "The Matrix", "poster_path": "/m.jpg"}],
            "total_results": 100000,
        }

        data = tmdb.discover(MediaTypes.MOVIE.value, "trending", 2)
        tmdb.discover(MediaTypes.MOVIE.value, "trending", 2)

        self.assertEqual(mock_request.call_count, 1)
        self.assertIn("trending/movie/week", mock_request.call_args.args[2])
        self.assertEqual(data["results"][0]["title"], "The Matrix")
        self.assertEqual(data["results"][0]["media_type"], MediaTypes.MOVIE.value)
        self.assertEqual(data["total_results"], 10000)


class SearchAllTests(DiscoveryTestCase):
    """Test searching every media type at once."""

    @patch("app.providers.services.search")
    def test_search_all(self, mock_search):
        """Every enabled type gets a section, a failing provider only its own."""

        def search(media_type, _query, _page, _source=None):
            if media_type == MediaTypes.GAME.value:
                response = MagicMock(status_code=500, text="down")
                raise services.ProviderAPIError(
                    Sources.IGDB.value,
                    requests.exceptions.HTTPError(response=response),
                )
            return chart_page(media_type, [f"{media_type} result"])

        mock_search.side_effect = search

        response = self.client.get(
            reverse("search"),
            {"media_type": "all", "q": "dune"},
        )

        self.assertEqual(response.status_code, 200)
        sections = {
            section["media_type"]: section for section in response.context["sections"]
        }
        self.assertNotIn(MediaTypes.SEASON.value, sections)
        self.assertEqual(len(sections[MediaTypes.MOVIE.value]["results"]), 1)
        self.assertIsNotNone(sections[MediaTypes.GAME.value]["error"])
        self.assertContains(response, "movie result")
        # searching everything does not change the remembered search type
        self.user.refresh_from_db()
        self.assertNotEqual(self.user.last_search_type, "all")


class PersonTests(DiscoveryTestCase):
    """Test the in-app person page."""

    @patch("app.providers.tmdb.person")
    def test_person_page(self, mock_person):
        """The page lists the credits and how many of them were watched."""
        mock_person.return_value = PERSON
        fakes.make_movie(self.user, "603")

        response = self.client.get(
            reverse("person_details", args=["tmdb", 6384, "keanu-reeves"]),
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Keanu Reeves")
        self.assertContains(response, "John Wick")
        group = response.context["groups"][0]
        self.assertEqual(group["total"], 2)
        self.assertEqual(group["tracked"], 1)
        self.assertEqual(group["completed"], 1)

    @patch("app.providers.tmdb.person")
    def test_person_sorting(self, mock_person):
        """Credits sort by popularity or by date."""
        mock_person.return_value = PERSON
        url = reverse("person_details", args=["tmdb", 6384, "keanu-reeves"])

        by_votes = self.client.get(url).context["groups"][0]["results"]
        by_date = self.client.get(url, {"sort": "date"}).context["groups"][0]["results"]

        self.assertEqual(by_votes[0]["item"]["title"], "The Matrix")
        self.assertEqual(by_date[0]["item"]["title"], "John Wick")

    def test_person_page_is_tmdb_only(self):
        """Other sources have no people."""
        response = self.client.get(
            reverse("person_details", args=["mal", 1, "someone"]),
        )

        self.assertEqual(response.status_code, 404)


class TmdbHelperTests(TestCase):
    """Test the cast, crew and video helpers of the TMDB provider."""

    def test_get_videos(self):
        """Only YouTube videos are kept, official trailers first."""
        response = {
            "videos": {
                "results": [
                    {"site": "Vimeo", "key": "v", "type": "Trailer"},
                    {"site": "YouTube", "key": "clip", "type": "Clip", "name": "Clip"},
                    {"site": "YouTube", "key": "teaser", "type": "Teaser"},
                    {
                        "site": "YouTube",
                        "key": "fan",
                        "type": "Trailer",
                        "official": False,
                    },
                    {
                        "site": "YouTube",
                        "key": "official",
                        "type": "Trailer",
                        "official": True,
                        "name": "Official Trailer",
                    },
                ],
            },
        }

        videos = tmdb.get_videos(response)

        self.assertEqual(
            [video["key"] for video in videos],
            ["official", "fan", "teaser", "clip"],
        )
        self.assertEqual(videos[0]["name"], "Official Trailer")
        self.assertIn("official", videos[0]["image"])
        self.assertEqual(tmdb.get_videos({}), [])

    def test_get_movie_crew(self):
        """Key jobs are kept, one entry per person, directors first."""
        crew = [
            {"id": 1, "name": "Composer", "job": "Original Music Composer"},
            {"id": 2, "name": "Grip", "job": "Key Grip"},
            {"id": 3, "name": "Auteur", "job": "Screenplay"},
            {"id": 3, "name": "Auteur", "job": "Director"},
        ]

        members = tmdb.get_movie_crew(crew)

        self.assertEqual([member["name"] for member in members], ["Auteur", "Composer"])
        self.assertEqual(members[0]["jobs"][0], "Director")
        self.assertEqual(len(members[0]["jobs"]), 2)

    def test_get_tv_cast_and_crew(self):
        """TV credits come from the aggregate credits of every season."""
        cast = tmdb.get_tv_cast(
            [
                {
                    "id": 1,
                    "name": "Lead",
                    "roles": [{"character": "Hero"}],
                    "total_episode_count": 62,
                },
                {"id": 2, "name": "Guest", "roles": []},
            ],
        )
        self.assertEqual(cast[0]["character"], "Hero")
        self.assertEqual(cast[0]["episode_count"], 62)
        self.assertIsNone(cast[1]["character"])

        crew = tmdb.get_tv_crew(
            {"created_by": [{"id": 9, "name": "Creator"}]},
            [
                {
                    "id": 9,
                    "name": "Creator",
                    "jobs": [{"job": "Director", "episode_count": 5}],
                },
                {
                    "id": 8,
                    "name": "Busy Director",
                    "jobs": [{"job": "Director", "episode_count": 11}],
                },
            ],
        )
        self.assertEqual(crew[0]["jobs"], ["Creator", "Director"])
        self.assertEqual(crew[1]["name"], "Busy Director")

    def test_get_runtime_minutes_tv(self):
        """Episode length falls back to the latest episode."""
        self.assertEqual(tmdb.get_runtime_minutes_tv({"episode_run_time": [45]}), 45)
        self.assertEqual(
            tmdb.get_runtime_minutes_tv(
                {"episode_run_time": [], "last_episode_to_air": {"runtime": 58}},
            ),
            58,
        )
        self.assertIsNone(tmdb.get_runtime_minutes_tv({}))

    @patch("app.providers.tmdb.enrich_season_with_tv_data")
    @patch("app.providers.tmdb.process_season")
    @patch("app.providers.services.api_request")
    def test_season_batches_stay_within_append_limit(
        self,
        mock_request,
        mock_process,
        mock_enrich,
    ):
        """Long shows are fetched in batches TMDB accepts."""
        seasons = list(range(1, 24))
        mock_request.return_value = {
            key: {}
            for season in seasons
            for key in (f"season/{season}", f"season/{season}/watch/providers")
        }
        mock_process.return_value = {}
        mock_enrich.return_value = {}

        result, _ = tmdb.fetch_and_cache_seasons("1668", seasons, {"title": "Friends"})

        self.assertEqual(len(result), len(seasons))
        self.assertGreater(mock_request.call_count, 1)
        for call in mock_request.call_args_list:
            appends = call.kwargs["params"]["append_to_response"].split(",")
            self.assertLessEqual(len(appends), tmdb.MAX_APPENDS)

    def test_igdb_media(self):
        """Game screenshots and trailers get full size and preview images."""
        screenshots = igdb.get_screenshots({"screenshots": [{"image_id": "abc"}]})
        videos = igdb.get_videos({"videos": [{"video_id": "xyz", "name": "Trailer"}]})

        self.assertIn("abc", screenshots[0]["image"])
        self.assertIn("abc", screenshots[0]["thumbnail"])
        self.assertNotEqual(screenshots[0]["image"], screenshots[0]["thumbnail"])
        self.assertEqual(videos[0]["key"], "xyz")
        self.assertEqual(igdb.get_screenshots({}), [])
        self.assertEqual(igdb.get_videos({}), [])


class ExternalRatingsTests(DiscoveryTestCase):
    """Test the optional IMDb, Rotten Tomatoes and Metacritic ratings."""

    def test_disabled_without_api_key(self):
        """Without a key nothing is requested and nothing is shown."""
        with patch("app.providers.services.api_request") as mock_request:
            self.assertIsNone(omdb.ratings("tt0133093"))
            response = self.client.get(reverse("external_ratings", args=["tt0133093"]))

        mock_request.assert_not_called()
        self.assertEqual(response.status_code, 200)
        self.assertNotContains(response, "IMDB")

    @override_settings(OMDB_API="key")
    @patch("app.providers.services.api_request")
    def test_ratings(self, mock_request):
        """Ratings are parsed, shown and cached."""
        mock_request.return_value = {
            "Response": "True",
            "imdbRating": "8.7",
            "imdbVotes": "2,100,000",
            "Ratings": [
                {"Source": "Rotten Tomatoes", "Value": "83%"},
                {"Source": "Metacritic", "Value": "73/100"},
            ],
        }

        data = omdb.ratings("tt0133093")
        response = self.client.get(reverse("external_ratings", args=["tt0133093"]))

        self.assertEqual(data["imdb"]["score"], "8.7")
        self.assertEqual(data["rotten_tomatoes"], "83%")
        self.assertEqual(data["metacritic"], "73")
        self.assertEqual(mock_request.call_count, 1)
        self.assertContains(response, "8.7")
        self.assertContains(response, "83%")

    @override_settings(OMDB_API="key")
    @patch("app.providers.services.api_request")
    def test_unknown_title_and_errors(self, mock_request):
        """Unknown titles are cached as empty, errors are not fatal."""
        mock_request.return_value = {"Response": "False"}
        self.assertIsNone(omdb.ratings("tt0000001"))
        self.assertIsNone(omdb.ratings("tt0000001"))
        self.assertEqual(mock_request.call_count, 1)

        mock_request.side_effect = requests.exceptions.ConnectionError
        self.assertIsNone(omdb.ratings("tt0000002"))

    @override_settings(OMDB_API="key")
    @patch("app.providers.services.api_request")
    def test_only_imdb_ids_are_looked_up(self, mock_request):
        """Anything that is not an IMDb id is refused before any request."""
        response = self.client.get(reverse("external_ratings", args=["not-an-id"]))

        self.assertEqual(response.status_code, 404)
        mock_request.assert_not_called()
