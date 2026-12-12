from csv import DictReader
from datetime import UTC, datetime
from pathlib import Path

from django.contrib.auth import get_user_model
from django.test import TestCase

from app.models import (
    Game,
)
from integrations.imports import (
    hltb,
)

mock_path = Path(__file__).resolve().parent.parent / "mock_data"
app_mock_path = (
    Path(__file__).resolve().parent.parent.parent.parent / "app" / "tests" / "mock_data"
)


class GameReviewTests(TestCase):
    """Map HLTB review text independently of game notes and rating."""

    def test_game_review(self):
        """Keep general notes separate from the review."""
        with (mock_path / "import_hltb_game.csv").open(encoding="utf-8") as file:
            row = next(DictReader(file))
        row["Review Notes"] = "Great sound design."
        row["General Notes"] = "Try hard mode"
        user = get_user_model().objects.create_user("player")
        importer = hltb.HowLongToBeatImporter(None, user, "new")
        game = importer._create_media_instance(None, row)
        self.assertEqual(game.review, "Great sound design.")
        self.assertEqual(game.notes, "General: Try hard mode")
        self.assertEqual(game.score, 7)


class ImportHowLongToBeat(TestCase):
    """Test importing media from HowLongToBeat CSV."""

    def setUp(self):
        """Create user for the tests."""
        self.credentials = {"username": "test", "password": "12345"}
        self.user = get_user_model().objects.create_user(**self.credentials)
        with Path(mock_path / "import_hltb_game.csv").open("rb") as file:
            self.import_results = hltb.importer(file, self.user, "new")

    def test_import_counts(self):
        """Test basic counts of imported games."""
        self.assertEqual(Game.objects.filter(user=self.user).count(), 1)

    def test_historical_records(self):
        """Test historical records creation during import."""
        game = Game.objects.filter(user=self.user).first()
        self.assertEqual(game.history.count(), 1)
        self.assertEqual(
            game.history.first().history_date,
            datetime(2024, 2, 9, 15, 54, 48, tzinfo=UTC),
        )
