from unittest.mock import patch

from django.test import TestCase
from django.urls import reverse

from app.forms import get_form_class
from app.models import Book, Item, MediaTypes, Sources, Status
from app.tests import fakes
from users.models import User


class ReviewTests(TestCase):
    """Keep personal reviews separate from notes and provider metadata."""

    def test_all_tracking_forms_accept_reviews(self):
        """All media types, including manual episodes, accept multiline text."""
        for kind in MediaTypes.values:
            with self.subTest(kind=kind):
                form = get_form_class(kind)(
                    {
                        "media_type": kind,
                        "source": "manual",
                        "media_id": "1",
                        "status": Status.PLANNING,
                        "progress": "0",
                        "review": "First line\nSecond line",
                        "notes": "Private reminder",
                    },
                )
                self.assertTrue(form.is_valid(), form.errors)
                self.assertEqual(form.instance.review, "First line\nSecond line")
                if kind != MediaTypes.EPISODE:
                    self.assertEqual(form.instance.notes, "Private reminder")

    def test_edit_review(self):
        """Render a review safely, edit it, then remove it independently."""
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
        self.assertContains(response, 'name="review"', count=1)
        self.assertContains(response, 'name="notes"', count=1)
        for review in ("<b>Great</b>\nEnding", ""):
            self.client.post(
                reverse("media_save"),
                {
                    "instance_id": book.pk,
                    "source": item.source,
                    "media_type": item.media_type,
                    "media_id": item.media_id,
                    "status": book.status,
                    "progress": "0",
                    "review": review,
                    "notes": book.notes,
                },
            )
            book.refresh_from_db()
            self.assertEqual(book.review, review)
            self.assertEqual(book.notes, "My notes")
            self.assertEqual(book.history.first().review, review)
            response = self.client.get(details)
            if review:
                self.assertContains(response, "&lt;b&gt;Great&lt;/b&gt;<br>Ending")
            else:
                self.assertNotContains(response, "Your review")
