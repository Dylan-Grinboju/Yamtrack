from datetime import UTC, date, datetime

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse

from app import library
from app.models import MediaTypes, Movie, SavedView, Status
from app.tests import fakes
from users.models import MediaSortChoices, MediaStatusChoices

OTHER_CREDENTIALS = {"username": "other", "password": "12345"}


class LibraryTestCase(TestCase):
    """A user with a small movie list that has genres, dates and runtimes."""

    def setUp(self):
        """Create the user and four movies."""
        self.credentials = {"username": "test", "password": "12345"}
        self.user = get_user_model().objects.create_user(**self.credentials)
        self.client.login(**self.credentials)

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
            end_date=datetime(2026, 1, 10, tzinfo=UTC),
        )
        self.pulp = fakes.make_movie(
            self.user,
            "680",
            item_fields={
                "title": "Pulp Fiction",
                "genres": ["Thriller", "Crime"],
                "release_date": date(1994, 9, 10),
                "runtime_minutes": 154,
            },
            end_date=datetime(2026, 5, 3, tzinfo=UTC),
        )
        self.dune = fakes.make_movie(
            self.user,
            "438631",
            item_fields={
                "title": "Dune",
                "genres": ["Science Fiction", "Adventure"],
                "release_date": date(2021, 9, 15),
                "runtime_minutes": 155,
            },
            status=Status.PLANNING.value,
        )
        self.knight = fakes.make_movie(
            self.user,
            "155",
            item_fields={
                "title": "The Dark Knight",
                "genres": ["Action", "Action & Adventure"],
                "release_date": date(2008, 7, 16),
                "runtime_minutes": 90,
            },
            status=Status.PLANNING.value,
        )

    def titles(self, **filters):
        """Return the titles of the movie list for the given filters."""
        queryset = library.get_filtered_queryset(
            self.user,
            MediaTypes.MOVIE.value,
            MediaStatusChoices.ALL,
            "",
            library.ListFilters(**filters),
        )
        return sorted(media.item.title for media in queryset)


class ListFiltersTests(LibraryTestCase):
    """Test the genre, year and unrated filters."""

    def test_from_params_and_back(self):
        """Filters survive a round trip through query params."""
        filters = library.ListFilters.from_params(
            {"genre": " Action ", "year": "1990s", "unrated": "1"},
        )

        self.assertEqual(filters.genre, "Action")
        self.assertTrue(filters.unrated)
        self.assertEqual(
            filters.as_params(),
            {"genre": "Action", "year": "1990s", "unrated": "1"},
        )
        self.assertEqual(library.ListFilters().as_params(), {})
        self.assertEqual(library.ListFilters().as_query(), "")
        self.assertEqual(library.ListFilters(year="1999").as_query(), "?year=1999")

    def test_year_range(self):
        """A year is one year, a decade is ten, anything else is ignored."""
        self.assertEqual(library.ListFilters(year="1999").year_range(), (1999, 1999))
        self.assertEqual(library.ListFilters(year="1990s").year_range(), (1990, 1999))
        self.assertIsNone(library.ListFilters(year="soon").year_range())
        self.assertIsNone(library.ListFilters().year_range())

    def test_genre_matches_whole_names(self):
        """A genre matches as a whole name, not as part of another genre."""
        self.assertEqual(self.titles(genre="Action"), ["The Dark Knight", "The Matrix"])
        self.assertEqual(self.titles(genre="Adventure"), ["Dune"])
        self.assertEqual(self.titles(genre="action"), ["The Dark Knight", "The Matrix"])
        self.assertEqual(self.titles(genre="Western"), [])

    def test_genre_with_special_characters(self):
        """Genres with accents, quotes and wildcards match literally."""
        for genre in ("Animé", 'Sci-Fi "Classics"', "100% Action_"):
            with self.subTest(genre=genre):
                self.dune.item.genres = [genre]
                self.dune.item.save()
                self.assertEqual(self.titles(genre=genre), ["Dune"])

    def test_year_and_decade(self):
        """Release year filters by a single year or a whole decade."""
        self.assertEqual(self.titles(year="1990s"), ["Pulp Fiction", "The Matrix"])
        self.assertEqual(self.titles(year="2021"), ["Dune"])

    def test_unrated(self):
        """Unrated leaves out every item that has a score."""
        self.assertEqual(
            self.titles(unrated=True),
            ["Dune", "Pulp Fiction", "The Dark Knight"],
        )

    def test_filters_combine(self):
        """Filters narrow each other down."""
        self.assertEqual(
            self.titles(genre="Science Fiction", unrated=True),
            ["Dune"],
        )

    def test_facets(self):
        """The filter menu offers the genres and decades in the list."""
        facets = library.get_facets(self.user, MediaTypes.MOVIE.value)

        self.assertEqual(
            facets["genres"],
            [
                "Action",
                "Action & Adventure",
                "Adventure",
                "Crime",
                "Science Fiction",
                "Thriller",
            ],
        )
        self.assertEqual(facets["decades"], ["2020s", "2000s", "1990s"])


class ListSortTests(LibraryTestCase):
    """Test the sorts added to the media lists."""

    def sorted_titles(self, sort, status=MediaStatusChoices.ALL):
        """Return the titles of the movie list in the given order."""
        media_list = library.get_media_list(
            self.user,
            MediaTypes.MOVIE.value,
            status,
            sort,
            "",
            library.ListFilters(),
        )
        return [media.item.title for media in media_list]

    def test_sort_by_release_date(self):
        """Newest releases come first."""
        self.assertEqual(
            self.sorted_titles(MediaSortChoices.RELEASE_DATE),
            ["Dune", "The Dark Knight", "The Matrix", "Pulp Fiction"],
        )

    def test_sort_by_date_added(self):
        """The most recently added entries come first."""
        self.assertEqual(
            self.sorted_titles(MediaSortChoices.DATE_ADDED),
            ["The Dark Knight", "Dune", "Pulp Fiction", "The Matrix"],
        )

    def test_sort_by_time_left(self):
        """The quickest to finish comes first, finished entries last."""
        titles = self.sorted_titles(MediaSortChoices.TIME_LEFT)

        self.assertEqual(titles[:2], ["The Dark Knight", "Dune"])
        self.assertCountEqual(titles[2:], ["The Matrix", "Pulp Fiction"])

    def test_time_left(self):
        """Time left is the runtime of what remains, nothing once finished."""
        self.dune.max_progress = 1
        library.annotate_time_left(self.dune, MediaTypes.MOVIE.value)
        self.assertEqual(self.dune.time_left, {"count": None, "minutes": 155})

        library.annotate_time_left(self.matrix, MediaTypes.MOVIE.value)
        self.assertIsNone(self.matrix.time_left)

    def test_time_left_of_episodic_media(self):
        """Shows multiply the episodes left by the episode runtime."""
        season = fakes.make_season(self.user, runtime_minutes=30)
        season.max_progress = 10
        library.annotate_time_left(season, MediaTypes.SEASON.value)
        self.assertEqual(season.time_left, {"count": 10, "minutes": 300})

        season.max_progress = None
        library.annotate_time_left(season, MediaTypes.SEASON.value)
        self.assertIsNone(season.time_left)


class BulkEditTests(LibraryTestCase):
    """Test editing several entries at once."""

    def test_parse_bulk_value(self):
        """Statuses and scores are validated, an empty score clears."""
        parse = library.parse_bulk_value
        self.assertEqual(parse("status", {"status_value": "Paused"}), "Paused")
        self.assertEqual(parse("score", {"score_value": " 7.5 "}), 7.5)
        self.assertIsNone(parse("score", {"score_value": ""}))
        self.assertIsNone(parse("delete", {}))
        for action, params in (
            ("status", {"status_value": "Nope"}),
            ("score", {"score_value": "11"}),
            ("score", {"score_value": "high"}),
        ):
            with (
                self.subTest(action=action, params=params),
                self.assertRaises(
                    ValueError,
                ),
            ):
                parse(action, params)

    def test_bulk_status(self):
        """Only the selected entries change status."""
        url = reverse("bulk_edit", args=[MediaTypes.MOVIE.value])
        response = self.client.post(
            url,
            {
                "action": "status",
                "status_value": Status.PAUSED.value,
                "instance_ids": [self.dune.id, self.knight.id],
            },
        )

        self.assertEqual(response.status_code, 302)
        self.dune.refresh_from_db()
        self.knight.refresh_from_db()
        self.matrix.refresh_from_db()
        self.assertEqual(self.dune.status, Status.PAUSED.value)
        self.assertEqual(self.knight.status, Status.PAUSED.value)
        self.assertEqual(self.matrix.status, Status.COMPLETED.value)

    def test_bulk_score_and_clear(self):
        """A score is set on every selected entry, an empty one clears it."""
        url = reverse("bulk_edit", args=[MediaTypes.MOVIE.value])
        ids = [self.matrix.id, self.pulp.id]

        self.client.post(
            url,
            {"action": "score", "score_value": "8", "instance_ids": ids},
        )
        self.pulp.refresh_from_db()
        self.assertEqual(self.pulp.score, 8)

        self.client.post(
            url,
            {"action": "score", "score_value": "", "instance_ids": ids},
        )
        self.matrix.refresh_from_db()
        self.assertIsNone(self.matrix.score)

    def test_bulk_delete(self):
        """Deleting removes the selected entries only."""
        url = reverse("bulk_edit", args=[MediaTypes.MOVIE.value])

        self.client.post(url, {"action": "delete", "instance_ids": [self.dune.id]})

        self.assertFalse(Movie.objects.filter(id=self.dune.id).exists())
        self.assertEqual(Movie.objects.filter(user=self.user).count(), 3)

    def test_bulk_edit_ignores_other_users(self):
        """Entries of someone else are never touched."""
        other = get_user_model().objects.create_user(**OTHER_CREDENTIALS)
        theirs = fakes.make_movie(other, "13", status=Status.PLANNING.value)
        url = reverse("bulk_edit", args=[MediaTypes.MOVIE.value])

        self.client.post(url, {"action": "delete", "instance_ids": [theirs.id]})

        self.assertTrue(Movie.objects.filter(id=theirs.id).exists())

    def test_bulk_edit_rejects_bad_requests(self):
        """Nothing selected, an unknown action or a bad value is a 400."""
        url = reverse("bulk_edit", args=[MediaTypes.MOVIE.value])
        cases = (
            {"action": "status", "status_value": Status.PAUSED.value},
            {"action": "explode", "instance_ids": [self.dune.id]},
            {"action": "score", "score_value": "42", "instance_ids": [self.dune.id]},
        )
        for data in cases:
            with self.subTest(data=data):
                self.assertEqual(self.client.post(url, data).status_code, 400)


class ListViewTests(LibraryTestCase):
    """Test the list page, saved views, the rate queue and random picks."""

    def test_list_page_applies_filters(self):
        """The list page filters by the query string."""
        url = reverse("medialist", args=[self.user.username, MediaTypes.MOVIE.value])

        response = self.client.get(url, {"genre": "Crime", "layout": "grid"})

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Pulp Fiction")
        self.assertNotContains(response, "The Matrix")
        self.assertEqual(response.context["filters"].genre, "Crime")

    def test_list_page_shows_time_left(self):
        """Unfinished entries show how long they still take."""
        url = reverse("medialist", args=[self.user.username, MediaTypes.MOVIE.value])

        response = self.client.get(url, {"layout": "grid", "status": "Planning"})

        self.assertContains(response, "~2h 35m")

    def test_list_page_accepts_every_sort(self):
        """Every sort choice renders, in both layouts."""
        url = reverse("medialist", args=[self.user.username, MediaTypes.MOVIE.value])
        for sort in MediaSortChoices.values:
            for layout in ("grid", "table"):
                with self.subTest(sort=sort, layout=layout):
                    response = self.client.get(url, {"sort": sort, "layout": layout})
                    self.assertEqual(response.status_code, 200)

    def test_save_and_delete_view(self):
        """A saved view remembers the filters and can be removed."""
        url = reverse("saved_view_save", args=[MediaTypes.MOVIE.value])
        response = self.client.post(
            url,
            {
                "name": "Unrated action",
                "genre": "Action",
                "unrated": "1",
                "sort": "title",
                "status": "",
                "search": "",
                "evil": "ignored",
            },
        )

        view = SavedView.objects.get(user=self.user)
        self.assertEqual(view.name, "Unrated action")
        self.assertEqual(
            view.params,
            {"genre": "Action", "unrated": "1", "sort": "title"},
        )
        self.assertIn("genre=Action", response["Location"])

        # saving under the same name replaces the view
        self.client.post(url, {"name": "Unrated action", "year": "1990s"})
        view.refresh_from_db()
        self.assertEqual(view.params, {"year": "1990s"})
        self.assertEqual(SavedView.objects.count(), 1)

        self.client.post(reverse("saved_view_delete", args=[view.id]))
        self.assertFalse(SavedView.objects.exists())

    def test_saved_view_needs_a_name(self):
        """A view without a name is not saved."""
        url = reverse("saved_view_save", args=[MediaTypes.MOVIE.value])

        self.client.post(url, {"name": "  ", "genre": "Action"})

        self.assertFalse(SavedView.objects.exists())

    def test_cannot_delete_someone_elses_view(self):
        """Saved views are private to their owner."""
        other = get_user_model().objects.create_user(**OTHER_CREDENTIALS)
        view = SavedView.objects.create(
            user=other,
            media_type=MediaTypes.MOVIE.value,
            name="Theirs",
            params={},
        )

        response = self.client.post(reverse("saved_view_delete", args=[view.id]))

        self.assertEqual(response.status_code, 404)
        self.assertTrue(SavedView.objects.filter(id=view.id).exists())

    def test_rate_queue(self):
        """The queue lists finished titles without a score, newest first."""
        self.assertEqual(
            library.get_unrated(self.user, [MediaTypes.MOVIE.value]),
            [self.pulp],
        )

        response = self.client.get(reverse("rate_queue"))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Pulp Fiction")
        self.assertNotContains(response, "The Matrix")
        self.assertNotContains(response, "Dune")

    def test_random_pick_defaults_to_planning(self):
        """With no status chosen the pick comes from Planning."""
        url = reverse("random_pick", args=[MediaTypes.MOVIE.value])

        for _ in range(5):
            response = self.client.get(url)
            self.assertEqual(response.status_code, 302)
            self.assertRegex(response["Location"], r"/(438631|155)/")

    def test_random_pick_respects_filters(self):
        """Filters narrow the pool the pick comes from."""
        url = reverse("random_pick", args=[MediaTypes.MOVIE.value])

        response = self.client.get(url, {"genre": "Adventure"})
        self.assertIn("/438631/", response["Location"])

        response = self.client.get(url, {"status": "Completed", "year": "1999"})
        self.assertIn("/603/", response["Location"])

    def test_random_pick_with_nothing_to_pick(self):
        """An empty pool goes back with a message instead of failing."""
        url = reverse("random_pick", args=[MediaTypes.MOVIE.value])

        response = self.client.get(url, {"genre": "Western"}, follow=True)

        self.assertEqual(response.status_code, 200)
        messages = [str(message) for message in response.context["messages"]]
        self.assertTrue(any("No movies" in message for message in messages))
