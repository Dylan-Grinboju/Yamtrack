"""Preferences stays usable when TMDB can't list watch provider regions."""

from unittest.mock import patch

import requests
from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.test import TestCase
from django.urls import reverse

from users.models import WATCH_PROVIDER_REGION_UNSET, DateFormatChoices


def server_error(**_kwargs):
    """Return a TMDB response that fails with HTTP 503."""
    response = requests.Response()
    response.status_code = 503
    response._content = b"Service Unavailable"
    response.url = "https://api.themoviedb.org/3/watch/providers/regions"
    return response


class PreferencesProviderOutageTests(TestCase):
    """Cold cache plus an unreachable or failing TMDB must not break the page."""

    url = reverse("preferences")
    outages = {
        "unreachable": {"side_effect": requests.exceptions.ConnectionError("down")},
        "timeout": {"side_effect": requests.exceptions.Timeout("slow")},
        "server error": {"side_effect": server_error},
    }

    def setUp(self):
        """Log in a user with a saved region and start from a cold cache."""
        cache.clear()
        self.addCleanup(cache.clear)
        self.user = get_user_model().objects.create_user(
            username="viewer",
            watch_provider_region="GB",
        )
        self.client.force_login(self.user)

    def outage(self, kind):
        """Make every TMDB request fail the given way for the rest of the test."""
        patcher = patch("app.providers.services.session.get", **self.outages[kind])
        request = patcher.start()
        self.addCleanup(patcher.stop)
        return request

    def test_get_renders_saved_region_during_outage(self):
        """The page loads, keeps the saved region selected and explains why."""
        for kind in self.outages:
            with self.subTest(kind=kind):
                cache.clear()
                request = self.outage(kind)
                response = self.client.get(self.url)
                self.assertEqual(response.status_code, 200)
                self.assertTrue(request.called)
                self.assertTrue(response.context["watch_provider_unavailable"])
                self.assertEqual(
                    response.context["watch_provider_choices"],
                    [("", "Disabled"), ("GB", "GB")],
                )
                self.assertContains(
                    response,
                    '<option value="GB" selected>GB</option>',
                    html=True,
                )
                self.assertContains(response, "can't be loaded from TMDB")
                # Unrelated preferences are still offered.
                self.assertContains(response, 'name="date_format"')

    def test_get_without_saved_region_offers_only_disabled(self):
        """A user who never chose a region just sees the disabled option."""
        self.user.watch_provider_region = WATCH_PROVIDER_REGION_UNSET
        self.user.save()
        self.outage("unreachable")
        response = self.client.get(self.url)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            response.context["watch_provider_choices"],
            [("", "Disabled")],
        )

    def test_post_saves_other_preferences_and_keeps_region(self):
        """Saving during an outage updates everything else and keeps the region."""
        for kind in self.outages:
            for region in ("GB", "US", "XX"):
                with self.subTest(kind=kind, region=region):
                    cache.clear()
                    self.outage(kind)
                    response = self.client.post(
                        self.url,
                        {
                            "watch_provider_region": region,
                            "date_format": DateFormatChoices.US,
                            "progress_bar": "on",
                        },
                    )
                    self.assertRedirects(
                        response,
                        self.url,
                        fetch_redirect_response=False,
                    )
                    self.user.refresh_from_db()
                    self.assertEqual(self.user.watch_provider_region, "GB")
                    self.assertEqual(self.user.date_format, DateFormatChoices.US)
                    self.assertTrue(self.user.progress_bar)

    def test_omitted_region_during_outage_keeps_region(self):
        """Saving other fields alone must not reset the region."""
        self.outage("unreachable")
        self.client.post(self.url, {"date_format": DateFormatChoices.US})
        self.user.refresh_from_db()
        self.assertEqual(self.user.watch_provider_region, "GB")

    def test_post_disabled_during_outage_clears_region(self):
        """Choosing Disabled is honoured without the region list."""
        self.outage("unreachable")
        self.client.post(self.url, {"watch_provider_region": ""})
        self.user.refresh_from_db()
        self.assertEqual(self.user.watch_provider_region, WATCH_PROVIDER_REGION_UNSET)

    def test_recovery_validates_against_live_regions(self):
        """Once TMDB answers again the full list is used and cached."""
        with patch("app.providers.services.session.get", **self.outages["unreachable"]):
            self.assertEqual(self.client.get(self.url).status_code, 200)

        regions = {
            "results": [
                {"iso_3166_1": "US", "english_name": "United States"},
                {"iso_3166_1": "GB", "english_name": "United Kingdom"},
            ],
        }
        with patch("app.providers.services.session.get") as request:
            request.return_value.json.return_value = regions
            request.return_value.raise_for_status.return_value = None
            response = self.client.get(self.url)
            self.assertFalse(response.context["watch_provider_unavailable"])
            self.assertNotContains(response, "can't be loaded from TMDB")
            self.assertContains(
                response,
                '<option value="GB" selected>United Kingdom</option>',
                html=True,
            )
            self.client.post(self.url, {"watch_provider_region": "US"})
            self.user.refresh_from_db()
            self.assertEqual(self.user.watch_provider_region, "US")
            self.assertEqual(request.call_count, 1)
