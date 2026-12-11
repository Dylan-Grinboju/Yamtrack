import csv
from datetime import UTC, date, datetime
from io import BytesIO, StringIO

from django.contrib.auth import get_user_model
from django.test import TestCase

from app.models import TV, Episode, Item
from app.tests import fakes
from integrations import exports
from integrations.imports import yamtrack


class BackupRoundTripTests(TestCase):
    """Test that the CSV backup keeps episode ratings and skips."""

    def setUp(self):
        """Create a season with a rated and a skipped episode."""
        self.user = get_user_model().objects.create_user(
            username="test",
            password="12345",  # noqa: S106
        )
        fakes.patch_metadata(self, episodes=5)
        self.season = fakes.make_season(
            self.user,
            genres=["Drama"],
            release_date=date(2020, 1, 1),
            runtime_minutes=30,
        )
        self.season.watch(1, datetime(2026, 5, 1, 20, 0, tzinfo=UTC))
        Episode.objects.filter(related_season=self.season).update(score=8)
        self.season.skip(2)

    def export(self):
        """Return the backup as CSV text."""
        return "".join(exports.generate_rows(self.user))

    def test_export_columns(self):
        """Episode fields are exported, provider metadata is not."""
        rows = list(csv.DictReader(StringIO(self.export())))

        self.assertIn("skipped", rows[0])
        self.assertIn("score", rows[0])
        for field in exports.ITEM_FIELDS_NOT_EXPORTED:
            self.assertNotIn(field, rows[0])

        episodes = {
            row["episode_number"]: row for row in rows if row["media_type"] == "episode"
        }
        self.assertEqual(episodes["1"]["score"], "8.0")
        self.assertEqual(episodes["1"]["skipped"], "False")
        self.assertEqual(episodes["2"]["skipped"], "True")
        self.assertEqual(episodes["2"]["end_date"], "")

    def test_import_restores_ratings_and_skips(self):
        """Importing a backup brings the rating and the skip marker back."""
        backup = self.export().encode()
        TV.objects.filter(user=self.user).delete()
        Item.objects.all().delete()

        yamtrack.importer(BytesIO(backup), self.user, "new")

        episodes = {
            episode.item.episode_number: episode
            for episode in Episode.objects.filter(related_season__user=self.user)
        }
        self.assertEqual(len(episodes), 2)
        self.assertEqual(episodes[1].score, 8)
        self.assertFalse(episodes[1].skipped)
        self.assertIsNotNone(episodes[1].end_date)
        self.assertTrue(episodes[2].skipped)
        self.assertIsNone(episodes[2].score)
        # provider metadata is fetched again in the background
        self.assertIsNone(episodes[1].item.metadata_synced_at)

    def test_import_of_an_older_backup(self):
        """Backups made before these columns existed still import."""
        rows = list(csv.DictReader(StringIO(self.export())))
        for row in rows:
            del row["skipped"]
            if row["media_type"] == "episode":
                row["score"] = ""
        old_backup = StringIO()
        writer = csv.DictWriter(old_backup, fieldnames=rows[0].keys())
        writer.writeheader()
        writer.writerows(rows)
        TV.objects.filter(user=self.user).delete()

        yamtrack.importer(BytesIO(old_backup.getvalue().encode()), self.user, "new")

        episodes = Episode.objects.filter(related_season__user=self.user)
        self.assertEqual(episodes.count(), 2)
        self.assertFalse(episodes.filter(skipped=True).exists())
        self.assertFalse(episodes.filter(score__isnull=False).exists())
