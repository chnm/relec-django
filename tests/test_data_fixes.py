import importlib

import pytest
from django.apps import apps

from tests.factories import CensusScheduleFactory

fix = importlib.import_module("census.migrations.0034_fix_episcopal_schedule_titles")


@pytest.mark.django_db
def test_episcopal_title_fix_only_touches_the_typo():
    typo = CensusScheduleFactory(schedule_title="Methodist Eiscopal Church: 5912")
    other = CensusScheduleFactory(schedule_title="Protestant Episcopal Church: 12")

    fix.fix_titles(apps, None)
    fix.fix_titles(apps, None)  # idempotent

    typo.refresh_from_db()
    other.refresh_from_db()
    assert typo.schedule_title == "Methodist Episcopal Church: 5912"
    assert other.schedule_title == "Protestant Episcopal Church: 12"
