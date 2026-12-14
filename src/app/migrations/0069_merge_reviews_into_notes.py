from django.db import migrations, models
from django.db.models.functions import Concat

MEDIA = [
    prefix + name
    for name in (
        "anime", "basicmedia", "boardgame", "book", "comic",
        "game", "manga", "movie", "season", "tv",
    )
    for prefix in ("", "historical")
]


def merge_reviews(apps, schema_editor):
    """Preserve both texts on each tracking entry and historical snapshot."""
    for name in MEDIA:
        model = apps.get_model("app", name)
        rows = model.objects.using(schema_editor.connection.alias)
        rows.exclude(review="").exclude(review=models.F("notes")).update(
            notes=models.Case(
                models.When(notes="", then=models.F("review")),
                default=Concat("notes", models.Value("\n\n"), "review",
                               output_field=models.TextField()),
            ),
        )


class Migration(migrations.Migration):
    dependencies = [("app", "0068_book_follows")]

    operations = [
        migrations.RenameField("episode", "review", "notes"),
        migrations.RenameField("historicalepisode", "review", "notes"),
        migrations.RunPython(merge_reviews, migrations.RunPython.noop),
        *(migrations.RemoveField(name, "review") for name in MEDIA),
    ]
