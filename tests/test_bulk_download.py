import csv
import json

import pytest
from django.core.management import call_command
from django.urls import reverse

from census.management.commands.export_congregations_csv import (
    BULK_CSV_NAME,
    BULK_META_NAME,
    COLUMNS,
    column_dictionary,
)
from tests.factories import (
    CensusScheduleFactory,
    MembershipFactory,
    ReligiousBodyFactory,
)


@pytest.fixture
def media(settings, tmp_path):
    settings.MEDIA_ROOT = tmp_path
    settings.MEDIA_URL = "/media/"
    return tmp_path


def read_published(media):
    with open(media / BULK_CSV_NAME, newline="", encoding="utf-8") as fh:
        return list(csv.DictReader(fh))


@pytest.mark.django_db
def test_publish_writes_every_record_with_unique_keys(media):
    approved = CensusScheduleFactory(schedule_id="7a", transcription_status="approved")
    draft = CensusScheduleFactory(schedule_id="7a", transcription_status="in_progress")
    rb_approved = ReligiousBodyFactory(census_record=approved, name="First Church")
    rb_draft = ReligiousBodyFactory(census_record=draft, name="Second Church")
    MembershipFactory(
        census_record=approved, religious_body=rb_approved, total_members_by_sex=150
    )

    call_command("export_congregations_csv", "--publish")

    rows = read_published(media)
    assert list(rows[0].keys()) == COLUMNS
    by_id = {int(r["id"]): r for r in rows}
    assert set(by_id) == {rb_approved.id, rb_draft.id}
    # schedule_id is shared; record_id tells the schedules apart.
    assert by_id[rb_approved.id]["schedule_id"] == by_id[rb_draft.id]["schedule_id"] == "7a"
    assert by_id[rb_approved.id]["record_id"] == str(approved.id)
    assert by_id[rb_draft.id]["record_id"] == str(draft.id)
    assert by_id[rb_approved.id]["total_members_by_sex"] == "150"
    assert by_id[rb_draft.id]["transcription_status"] == "in_progress"

    meta = json.loads((media / BULK_META_NAME).read_text())
    assert meta["row_count"] == 2
    assert meta["size_bytes"] == (media / BULK_CSV_NAME).stat().st_size
    assert meta["generated_at"]


@pytest.mark.django_db
def test_republish_replaces_the_file_at_the_same_key(media):
    ReligiousBodyFactory()
    call_command("export_congregations_csv", "--publish")
    ReligiousBodyFactory()
    call_command("export_congregations_csv", "--publish")

    assert len(read_published(media)) == 2
    assert sorted(p.name for p in (media / "downloads").iterdir()) == [
        "religious-bodies.csv",
        "religious-bodies.json",
    ]


@pytest.mark.django_db
def test_publish_refuses_status_filter(media):
    with pytest.raises(SystemExit):
        call_command("export_congregations_csv", "--publish", "--status", "approved")
    assert not (media / BULK_CSV_NAME).exists()


@pytest.mark.django_db
def test_download_url_404s_until_published_then_redirects(client, media):
    url = reverse("census-bulk-download")
    assert url == "/census/api/download/religious-bodies.csv"
    assert client.get(url).status_code == 404

    ReligiousBodyFactory()
    call_command("export_congregations_csv", "--publish")

    response = client.get(url)
    assert response.status_code == 302
    assert response["Location"] == "/media/" + BULK_CSV_NAME


@pytest.mark.django_db
def test_api_root_and_docs_describe_the_download(client, media):
    ReligiousBodyFactory()
    call_command("export_congregations_csv", "--publish")

    bulk = client.get(reverse("census-api-root")).json()["bulk_download"]
    assert bulk["csv"].endswith("/census/api/download/religious-bodies.csv")
    assert bulk["file"]["row_count"] == 1

    html = client.get(reverse("api_documentation")).content.decode()
    assert 'id="bulk-download"' in html
    assert "/census/api/download/religious-bodies.csv" in html
    assert "1 rows" in html
    for column, _ in column_dictionary():
        assert f'<span class="param-name">{column}</span>' in html


@pytest.mark.django_db
def test_docs_say_when_the_download_is_missing(client, media):
    html = client.get(reverse("api_documentation")).content.decode()
    assert "The file has not been generated yet." in html


def test_every_column_has_a_description():
    described = column_dictionary()
    assert [c for c, _ in described] == COLUMNS
    assert all(desc for _, desc in described)
