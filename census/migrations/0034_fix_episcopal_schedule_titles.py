from django.db import migrations
from django.db.models import Value
from django.db.models.functions import Replace

TYPO = "Methodist Eiscopal Church"
FIXED = "Methodist Episcopal Church"


def fix_titles(apps, schema_editor):
    # Bulk update: simple_history records no per-row history for this
    # mechanical spelling fix; the migration itself is the record.
    CensusSchedule = apps.get_model("census", "CensusSchedule")
    CensusSchedule.objects.filter(schedule_title__contains=TYPO).update(
        schedule_title=Replace("schedule_title", Value(TYPO), Value(FIXED))
    )


class Migration(migrations.Migration):
    dependencies = [("census", "0033_seed_transcription_models")]

    operations = [migrations.RunPython(fix_titles, migrations.RunPython.noop)]
