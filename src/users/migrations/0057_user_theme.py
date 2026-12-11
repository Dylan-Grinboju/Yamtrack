from django.db import migrations, models

from users.themes import theme_choices


class Migration(migrations.Migration):
    dependencies = [("users", "0056_user_home_hide_unreleased")]

    operations = [
        migrations.AddField(
            model_name="user",
            name="theme",
            field=models.CharField(max_length=40, choices=theme_choices, default="classic"),
        ),
        migrations.AlterField(
            model_name="user",
            name="theme",
            field=models.CharField(max_length=40, choices=theme_choices, default="matte-black"),
        ),
    ]
