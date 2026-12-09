import csv
import gzip
import json
from decimal import Decimal

import pyarrow as pa
import pyarrow.parquet as pq
import pytest
from django.core.management import call_command
from django.urls import reverse

from census.management.commands.export_congregations_csv import (
    BULK_FILES,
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
    with open(media / BULK_FILES["csv"], newline="", encoding="utf-8") as fh:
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
    assert meta["generated_at"]
    assert {f["format"]: f["size_bytes"] for f in meta["files"]} == {
        fmt: (media / name).stat().st_size for fmt, name in BULK_FILES.items()
    }


@pytest.mark.django_db
def test_gzip_decompresses_to_exactly_the_csv(media):
    ReligiousBodyFactory.create_batch(3)
    call_command("export_congregations_csv", "--publish")

    csv_bytes = (media / BULK_FILES["csv"]).read_bytes()
    assert gzip.decompress((media / BULK_FILES["csv.gz"]).read_bytes()) == csv_bytes


@pytest.mark.django_db
def test_parquet_keeps_types_and_nulls(media):
    schedule = CensusScheduleFactory(schedule_id="7a")
    with_members = ReligiousBodyFactory(
        census_record=schedule, edifice_value=Decimal("1250.50"), has_pastors_residence=True
    )
    MembershipFactory(
        census_record=schedule,
        religious_body=with_members,
        total_members_by_sex=150,
        male_members=None,
    )
    without_members = ReligiousBodyFactory(census_record=CensusScheduleFactory(schedule_id="12"))

    call_command("export_congregations_csv", "--publish")

    table = pq.read_table(media / BULK_FILES["parquet"])
    assert table.column_names == COLUMNS
    assert table.schema.field("id").type == pa.int64()
    assert table.schema.field("schedule_id").type == pa.string()
    assert table.schema.field("total_members_by_sex").type == pa.int64()
    assert table.schema.field("has_location").type == pa.bool_()
    assert table.schema.field("edifice_value").type == pa.decimal128(12, 2)

    by_id = {r["id"]: r for r in table.to_pylist()}
    first, second = by_id[with_members.id], by_id[without_members.id]
    assert first["schedule_id"] == "7a"
    assert first["total_members_by_sex"] == 150
    assert first["male_members"] is None  # blank stays null, never 0
    assert first["edifice_value"] == Decimal("1250.50")
    assert first["has_pastors_residence"] is True
    assert second["total_members_by_sex"] is None


@pytest.mark.django_db
def test_republish_replaces_the_files_at_the_same_keys(media):
    ReligiousBodyFactory()
    call_command("export_congregations_csv", "--publish")
    ReligiousBodyFactory()
    call_command("export_congregations_csv", "--publish")

    assert len(read_published(media)) == 2
    assert pq.read_metadata(media / BULK_FILES["parquet"]).num_rows == 2
    assert sorted(p.name for p in (media / "downloads").iterdir()) == [
        "religious-bodies.csv",
        "religious-bodies.csv.gz",
        "religious-bodies.json",
        "religious-bodies.parquet",
    ]


@pytest.mark.django_db
def test_publish_refuses_status_filter(media):
    with pytest.raises(SystemExit):
        call_command("export_congregations_csv", "--publish", "--status", "approved")
    assert not (media / BULK_FILES["csv"]).exists()


@pytest.mark.django_db
@pytest.mark.parametrize("fmt", list(BULK_FILES))
def test_download_url_404s_until_published_then_redirects(client, media, fmt):
    url = reverse("census-bulk-download", kwargs={"fmt": fmt})
    assert url == f"/census/api/download/religious-bodies.{fmt}"
    assert client.get(url).status_code == 404

    ReligiousBodyFactory()
    call_command("export_congregations_csv", "--publish")

    response = client.get(url)
    assert response.status_code == 302
    assert response["Location"] == "/media/" + BULK_FILES[fmt]


@pytest.mark.django_db
def test_publish_and_download_use_the_downloads_storage(client, settings, tmp_path):
    settings.MEDIA_ROOT = tmp_path / "default"
    settings.STORAGES = {
        **settings.STORAGES,
        "downloads": {
            "BACKEND": "django.core.files.storage.FileSystemStorage",
            "OPTIONS": {"location": tmp_path / "downloads", "base_url": "/dl/"},
        },
    }
    ReligiousBodyFactory()

    call_command("export_congregations_csv", "--publish")

    for name in [*BULK_FILES.values(), BULK_META_NAME]:
        assert (tmp_path / "downloads" / name).exists()
    response = client.get(reverse("census-bulk-download", kwargs={"fmt": "csv.gz"}))
    assert response["Location"] == "/dl/" + BULK_FILES["csv.gz"]


@pytest.mark.django_db
def test_unknown_download_format_404s(client, media):
    ReligiousBodyFactory()
    call_command("export_congregations_csv", "--publish")
    assert client.get("/census/api/download/religious-bodies.json").status_code == 404


@pytest.mark.django_db
def test_api_root_and_docs_describe_the_downloads(client, media):
    ReligiousBodyFactory()
    call_command("export_congregations_csv", "--publish")

    bulk = client.get(reverse("census-api-root")).json()["bulk_download"]
    assert bulk["row_count"] == 1
    assert set(bulk["files"]) == set(BULK_FILES)
    for fmt, entry in bulk["files"].items():
        assert entry["url"].endswith(f"/census/api/download/religious-bodies.{fmt}")
        assert entry["size_bytes"] == (media / BULK_FILES[fmt]).stat().st_size

    html = client.get(reverse("api_documentation")).content.decode()
    assert 'id="bulk-download"' in html
    for fmt in BULK_FILES:
        assert f"/census/api/download/religious-bodies.{fmt}</a>" in html
    assert "1 rows" in html
    for column, _ in column_dictionary():
        assert f'<span class="param-name">{column}</span>' in html


@pytest.mark.django_db
def test_docs_say_when_the_download_is_missing(client, media):
    html = client.get(reverse("api_documentation")).content.decode()
    assert "The files have not been generated yet." in html


def test_every_column_has_a_description():
    described = column_dictionary()
    assert [c for c, _ in described] == COLUMNS
    assert all(desc for _, desc in described)
