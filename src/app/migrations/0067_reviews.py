from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("app", "0066_readingpick"),
    ]

    operations = [
        migrations.AddField(
            model_name=prefix + name,
            name="review",
            field=models.TextField(blank=True, default=""),
        )
        for name in (
            "anime", "basicmedia", "boardgame", "book", "comic", "episode",
            "game", "manga", "movie", "season", "tv",
        )
        for prefix in ("", "historical")
    ]
