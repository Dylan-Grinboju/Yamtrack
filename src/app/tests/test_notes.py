from unittest.mock import patch

from django.test import TestCase
from django.urls import reverse

from app.forms import get_form_class
from app.models import Book, Item, MediaTypes, Sources, Status
from app.tests import fakes
from users.models import User


class NotesTests(TestCase):
    """Tracking forms have one free-text field."""

    def test_tracking_forms(self):
        """All media types use notes."""
        for kind in MediaTypes.values:
            with self.subTest(kind=kind):
                fields = get_form_class(kind).base_fields
                self.assertIn("notes", fields)
                self.assertNotIn("review", fields)

    def test_edit_notes(self):
        """Render notes safely, edit them, then remove them."""
        user = User.objects.create_user("reader")
        self.client.force_login(user)
        self.enterContext(patch.object(Item, "fetch_releases"))
        item = fakes.make_item("book", source=Sources.MANUAL)
        book = Book.objects.create(
            user=user,
            item=item,
            status=Status.DROPPED,
            notes="My notes",
        )
        args = [item.source, item.media_type, item.media_id]
        details = reverse("media_details", args=[*args, "book"])
        modal = reverse("track_modal", args=args)
        response = self.client.get(modal, {"return_url": details})
        self.assertNotContains(response, 'name="review"')
        self.assertContains(response, 'name="notes"', count=1)
        for notes in ("<b>Great</b>\nEnding", ""):
            self.client.post(
                reverse("media_save"),
                {
                    "instance_id": book.pk,
                    "source": item.source,
                    "media_type": item.media_type,
                    "media_id": item.media_id,
                    "status": book.status,
                    "progress": "0",
                    "notes": notes,
                },
            )
            book.refresh_from_db()
            self.assertEqual(book.notes, notes)
            self.assertEqual(book.history.first().notes, notes)
            response = self.client.get(details)
            if notes:
                self.assertContains(response, "&lt;b&gt;Great&lt;/b&gt;<br>Ending")
            else:
                self.assertNotContains(response, "Ending")
