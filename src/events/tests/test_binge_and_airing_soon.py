from datetime import timedelta
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.test import TestCase
from django.utils import timezone

from app.models import Anime, MediaTypes, Sources, Status
from app.tests import fakes
from events import notifications
from events.models import Event
from users.forms import NotificationSettingsForm


class BingeReadyTests(TestCase):
    """Test the "finished airing, ready to binge" notification."""

    def setUp(self):
        """Create a user behind on a season whose finale just aired."""
        cache.clear()
        self.user = get_user_model().objects.create_user(
            username="binger",
            password="12345",  # noqa: S106
            notification_urls="https://example.com/notify",
            binge_notifications_enabled=True,
        )
        fakes.patch_metadata(self, episodes=8)
        self.season = fakes.make_season(self.user)
        self.season.watch(1, timezone.now())
        self.finale = Event.objects.create(
            item=self.season.item,
            content_number=8,
            datetime=timezone.now() - timedelta(minutes=5),
        )

    def send(self):
        """Run the notification and return the (title, body) pairs sent."""
        with patch("events.notifications.send_user_notification") as mock_send:
            notifications.send_binge_ready()
        return [(call.args[2], call.args[3]) for call in mock_send.call_args_list]

    def test_finale_notifies_users_who_are_behind(self):
        """A finished season with episodes left to watch is announced once."""
        sent = self.send()

        self.assertEqual(len(sent), 1)
        title, body = sent[0]
        self.assertIn("Ready to Binge", title)
        self.assertIn("Test Show S1", body)
        self.assertIn("all 8 episodes are out, 7 to watch", body)

        # the same finale is not announced again on the next run
        self.assertEqual(self.send(), [])

    def test_not_a_finale_while_episodes_are_still_coming(self):
        """An episode with a later one on the calendar is not a finale."""
        Event.objects.create(
            item=self.season.item,
            content_number=9,
            datetime=timezone.now() + timedelta(days=7),
        )

        self.assertFalse(notifications.is_season_finale(self.finale))
        self.assertEqual(self.send(), [])

    def test_not_a_finale_when_the_show_announces_more(self):
        """The show metadata can know of an episode the calendar lacks."""
        with patch("app.providers.services.get_media_metadata") as mock_metadata:
            mock_metadata.return_value = {"next_episode_season": 1}
            self.assertFalse(notifications.is_season_finale(self.finale))

            mock_metadata.return_value = {"next_episode_season": 2}
            self.assertTrue(notifications.is_season_finale(self.finale))

    def test_caught_up_users_are_left_alone(self):
        """Nothing to binge when all but one episode was watched."""
        for number in range(2, 8):
            self.season.watch(number, timezone.now())

        self.assertEqual(
            notifications.get_binge_backlog(self.user, self.finale, set()), 1
        )
        self.assertEqual(self.send(), [])

    def test_dropped_and_excluded_shows_are_ignored(self):
        """Dropped shows and excluded items never trigger the notification."""
        backlog = notifications.get_binge_backlog
        self.assertEqual(backlog(self.user, self.finale, set()), 7)
        self.assertIsNone(backlog(self.user, self.finale, {self.season.item.id}))

        self.season.related_tv.status = Status.DROPPED.value
        self.season.related_tv.save()
        self.assertIsNone(backlog(self.user, self.finale, set()))

    def test_untracked_season_of_a_followed_show(self):
        """A new season of a show the user follows counts in full."""
        season_two = fakes.make_item(
            MediaTypes.SEASON.value,
            self.season.item.media_id,
            title="Test Show",
            season_number=2,
        )
        event = Event.objects.create(
            item=season_two,
            content_number=6,
            datetime=timezone.now(),
        )

        self.assertEqual(notifications.get_binge_backlog(self.user, event, set()), 6)

    def test_anime_backlog(self):
        """Anime compares the finale number with the progress."""
        item = fakes.make_item(MediaTypes.ANIME.value, "5", source=Sources.MAL.value)
        Anime.objects.bulk_create(
            [
                Anime(
                    item=item,
                    user=self.user,
                    status=Status.IN_PROGRESS.value,
                    progress=4,
                ),
            ],
        )
        event = Event.objects.create(
            item=item,
            content_number=12,
            datetime=timezone.now(),
        )

        self.assertTrue(notifications.is_season_finale(event))
        self.assertEqual(notifications.get_binge_backlog(self.user, event, set()), 8)

    def test_disabled_by_default(self):
        """Users who did not opt in get nothing."""
        self.user.binge_notifications_enabled = False
        self.user.save()

        self.assertEqual(self.send(), [])


class AiringSoonTests(TestCase):
    """Test the "X minutes before air" notification."""

    def setUp(self):
        """Create a user who wants 30 minutes of notice for an anime."""
        cache.clear()
        self.user = get_user_model().objects.create_user(
            username="early",
            password="12345",  # noqa: S106
            notification_urls="https://example.com/notify",
            airing_soon_minutes=30,
        )
        self.item = fakes.make_item(
            MediaTypes.ANIME.value,
            "5",
            source=Sources.MAL.value,
            title="Test Anime",
        )
        Anime.objects.bulk_create(
            [
                Anime(
                    item=self.item,
                    user=self.user,
                    status=Status.IN_PROGRESS.value,
                    progress=1,
                ),
            ],
        )

    def add_event(self, minutes_from_now, number=2):
        """Create a release that airs in the given number of minutes."""
        return Event.objects.create(
            item=self.item,
            content_number=number,
            datetime=timezone.now() + timedelta(minutes=minutes_from_now),
        )

    def send(self):
        """Run the notification and return the titles sent."""
        with patch("events.notifications.send_user_notification") as mock_send:
            notifications.send_airing_soon()
        return [call.args[2] for call in mock_send.call_args_list]

    def test_notifies_when_the_notice_period_starts(self):
        """A release entering the notice period is announced once."""
        self.add_event(minutes_from_now=28)

        sent = self.send()

        self.assertEqual(len(sent), 1)
        self.assertIn("Airing in 30 minutes", sent[0])
        self.assertEqual(self.send(), [])

    def test_ignores_releases_outside_the_notice_period(self):
        """Releases further away or already close are not announced."""
        self.add_event(minutes_from_now=90)
        self.add_event(minutes_from_now=10, number=3)

        self.assertEqual(self.send(), [])

    def test_off_when_minutes_is_zero(self):
        """Zero minutes turns the notification off."""
        self.user.airing_soon_minutes = 0
        self.user.save()
        self.add_event(minutes_from_now=28)

        self.assertEqual(self.send(), [])

    def test_untracked_releases_are_not_announced(self):
        """Only media the user tracks is announced."""
        Anime.objects.all().delete()
        self.add_event(minutes_from_now=28)

        self.assertEqual(self.send(), [])


class NotificationSettingsFormTests(TestCase):
    """Test the new notification settings."""

    def test_advance_notice_is_optional_and_bounded(self):
        """An empty notice means off, a day is the most."""
        base = {"notification_urls": "", "binge_notifications_enabled": "on"}

        form = NotificationSettingsForm(data={**base, "airing_soon_minutes": ""})
        self.assertTrue(form.is_valid(), form.errors)
        self.assertEqual(form.cleaned_data["airing_soon_minutes"], 0)
        self.assertTrue(form.cleaned_data["binge_notifications_enabled"])

        form = NotificationSettingsForm(data={**base, "airing_soon_minutes": "45"})
        self.assertTrue(form.is_valid(), form.errors)
        self.assertEqual(form.cleaned_data["airing_soon_minutes"], 45)

        form = NotificationSettingsForm(data={**base, "airing_soon_minutes": "5000"})
        self.assertFalse(form.is_valid())
