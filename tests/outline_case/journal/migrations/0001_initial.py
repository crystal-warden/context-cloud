from django.db import migrations, models


class Migration(migrations.Migration):
    initial = True
    dependencies = []
    operations = [migrations.CreateModel(name="Notebook", fields=[("title", models.CharField(max_length=80))])]
