from django.db import migrations, models


def keep_going(apps, schema_editor):
    return None


class Migration(migrations.Migration):
    dependencies = [("journal", "0002_note")]
    operations = [migrations.RunPython(keep_going)]
