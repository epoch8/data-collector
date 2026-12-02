from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("api", "0013_alter_collectoruser_admin_projects_and_more"),
    ]

    operations = [
        migrations.AddField(
            model_name="project",
            name="monolit_farm_id",
            field=models.PositiveIntegerField(
                blank=True,
                null=True,
                help_text="ID хозяйства в АИС «Монолит» (farm_id). Задаётся на карточке проекта.",
            ),
        ),
    ]
