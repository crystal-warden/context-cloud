from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("journal", "0001_initial")]
    operations = [migrations.CreateModel(name="Note", fields=[("body", models.TextField())])]
