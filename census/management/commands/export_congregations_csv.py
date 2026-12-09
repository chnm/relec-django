"""
Export full congregation-level data (one row per ReligiousBody) to CSV:
identity, county and denomination identifiers, location, membership, and
finances — for records at any transcription stage.

Membership and finance columns are only populated for transcribed records; for
un-digitized records they are blank, while the county/denomination identifiers
and schedule linkage are still present.

Runs directly against the ORM — no pagination, no HTTP timeouts.

Background: created 2026-07-07 for an external researcher who requested a
transfer of the full congregation-level data with county and denomination
identifiers, including records not yet fully digitized. The public
`/religious-bodies/` API is not a reliable bulk path (the urban_rural filter and
deep pagination time out with 502s), so this command is the supported way to
regenerate that export. Re-run any time; it reflects the current DB state.

Examples:
    uv run python manage.py export_congregations_csv -o congregations.csv
    uv run python manage.py export_congregations_csv --count        # counts only
    uv run python manage.py export_congregations_csv --status approved -o approved.csv
    uv run python manage.py export_congregations_csv --publish     # public bulk download
"""

import contextlib
import csv
import gzip
import io
import json
import sys
import tempfile

from django.core.files import File
from django.core.files.base import ContentFile
from django.core.files.storage import storages
from django.core.management.base import BaseCommand
from django.utils import timezone

from census.models import Membership, ReligiousBody

# Published bulk download (see --publish): fixed keys in default storage so the
# stable URLs /census/api/download/religious-bodies.<format> can redirect to them.
BULK_FILES = {
    "csv": "downloads/religious-bodies.csv",
    "csv.gz": "downloads/religious-bodies.csv.gz",
    "parquet": "downloads/religious-bodies.parquet",
}
BULK_META_NAME = "downloads/religious-bodies.json"
CHUNK = 2000  # rows per DB fetch and per Parquet record batch
ROW_GROUP_BATCHES = 25  # 50,000-row Parquet row groups: better compression, still small in memory

# Membership fields, copied verbatim from the first Membership row of each
# congregation (matches how the public API surfaces membership).
MEMBERSHIP_FIELDS = [
    "male_members",
    "female_members",
    "total_members_by_sex",
    "members_under_13",
    "members_13_and_older",
    "total_members_by_age",
    "sunday_school_num_officers_teachers",
    "sunday_school_num_scholars",
    "vbs_num_officers_teachers",
    "vbs_num_scholars",
    "weekday_num_officers_teachers",
    "weekday_num_scholars",
    "parochial_num_administrators",
    "parochial_num_elementary_teachers",
    "parochial_num_secondary_teachers",
    "parochial_num_elementary_scholars",
    "parochial_num_secondary_scholars",
]

# Finance fields live directly on ReligiousBody.
FINANCE_FIELDS = [
    "num_edifices",
    "edifice_value",
    "edifice_debt",
    "has_pastors_residence",
    "residence_value",
    "residence_debt",
    "expenses",
    "benevolences",
    "total_expenditures",
]

COLUMNS = (
    [
        # Identity / keys
        "id",
        "record_id",
        "schedule_id",
        "name",
        "transcription_status",
        "census_code",
        "division",
        # County
        "county_ahcb",
        "county_name",
        "state_name",
        # Denomination
        "denomination_id",
        "denomination_name",
        "family_census",
        "family_relec",
        # Location
        "has_location",
        "city_name",
        "lat",
        "lon",
        "address",
        "urban_rural_code",
    ]
    + MEMBERSHIP_FIELDS
    + FINANCE_FIELDS
)


# Column dictionary for the API docs. Membership and finance columns are
# described by their model verbose_name (see column_dictionary()).
COLUMN_DESCRIPTIONS = {
    "id": "Congregation ID; the same id as /census/api/religious-bodies/{id}/",
    "record_id": "Unique ID of the census schedule record (the API's record_id)",
    "schedule_id": "Schedule number as written on the form. Not unique; letter suffixes such as 7a are the Census Bureau's own numbering",
    "name": "Congregation name",
    "transcription_status": "Workflow stage of the schedule; 'approved' records are reviewed",
    "census_code": "Census Bureau code on the schedule",
    "division": "Division written on the schedule",
    "county_ahcb": "County ID from the Atlas of Historical County Boundaries",
    "county_name": "County name",
    "state_name": "State postal code",
    "denomination_id": "Denomination ID (the API's denomination_details.denomination_id)",
    "denomination_name": "Denomination name",
    "family_census": "Denomination family as the 1926 Census grouped it",
    "family_relec": "Denomination family as Religious Ecologies groups it",
    "has_location": "True when the schedule is matched to a populated place with coordinates",
    "city_name": "Matched populated place",
    "lat": "Latitude of the matched place",
    "lon": "Longitude of the matched place",
    "address": "Street address as transcribed",
    "urban_rural_code": "U, U+, or R as transcribed from the schedule",
}


def _model_field(col):
    model = Membership if col in MEMBERSHIP_FIELDS else ReligiousBody
    return model._meta.get_field(col)


def column_dictionary():
    """(column, description) pairs for every column, in file order."""
    return [
        (col, COLUMN_DESCRIPTIONS.get(col) or str(_model_field(col).verbose_name))
        for col in COLUMNS
    ]


def parquet_schema():
    """Arrow types per column; membership and finance types come from the model."""
    import pyarrow as pa  # lazy: views import this module, the web process needn't load pyarrow

    def arrow_type(col):
        if col in ("id", "record_id"):
            return pa.int64()
        if col in ("lat", "lon"):
            return pa.float64()
        if col == "has_location":
            return pa.bool_()
        if col in MEMBERSHIP_FIELDS or col in FINANCE_FIELDS:
            field = _model_field(col)
            kind = field.get_internal_type()
            if kind == "DecimalField":
                return pa.decimal128(field.max_digits, field.decimal_places)
            return {"IntegerField": pa.int64(), "BooleanField": pa.bool_()}[kind]
        return pa.string()  # schedule_id included: values like "7a" exist

    return pa.schema([(col, arrow_type(col)) for col in COLUMNS])


def bulk_metadata():
    """Metadata written by --publish, or None if the file was never published."""
    try:
        with storages["downloads"].open(BULK_META_NAME) as fh:
            return json.load(fh)
    except (FileNotFoundError, OSError, ValueError):
        return None


def write_rows(qs, handles, on_row=None):
    """Write qs as CSV to each text handle; returns (rows, rows with membership)."""
    writers = [csv.DictWriter(fh, fieldnames=COLUMNS) for fh in handles]
    for writer in writers:
        writer.writeheader()
    written = with_membership = 0
    for rb in qs.iterator(chunk_size=CHUNK):
        row = row_for(rb)
        for writer in writers:
            writer.writerow(row)
        if on_row:
            on_row(row)
        written += 1
        if row["total_members_by_sex"] is not None:
            with_membership += 1
    return written, with_membership


def base_queryset():
    return (
        ReligiousBody.objects.select_related(
            "denomination",
            "census_record",
            "census_record__county",
            "census_record__county__state",
            "census_record__populated_place",
        )
        .prefetch_related("membership")
        .order_by("census_record__schedule_id", "pk")
    )


def row_for(rb):
    cs = rb.census_record
    county = cs.county if cs else None
    pp = cs.populated_place if cs else None
    denom = rb.denomination
    # membership is prefetched; take the first row (matches the API).
    membership = next(iter(rb.membership.all()), None)

    row = {
        "id": rb.id,
        "record_id": cs.id if cs else None,
        "schedule_id": cs.schedule_id if cs else None,
        "name": rb.name or None,
        "transcription_status": cs.transcription_status if cs else None,
        "census_code": rb.census_code or None,
        "division": rb.division or None,
        "county_ahcb": county.ahcb_id if county else None,
        "county_name": county.name if county else None,
        "state_name": county.state.code if county and county.state else None,
        "denomination_id": denom.denomination_id if denom else None,
        "denomination_name": denom.name if denom else None,
        "family_census": denom.family_census if denom else None,
        "family_relec": denom.family_relec if denom else None,
        "has_location": pp is not None,
        "city_name": pp.name if pp else None,
        "lat": pp.lat if pp else None,
        "lon": pp.lon if pp else None,
        "address": rb.address or None,
        "urban_rural_code": rb.urban_rural_code or None,
    }
    for f in MEMBERSHIP_FIELDS:
        row[f] = getattr(membership, f) if membership else None
    for f in FINANCE_FIELDS:
        row[f] = getattr(rb, f)
    return row


class Command(BaseCommand):
    help = "Export full congregation-level data (county, denomination, membership, finances) to CSV."

    def add_arguments(self, parser):
        parser.add_argument(
            "-o", "--output", default=None,
            help="Output CSV path (default: stdout).",
        )
        parser.add_argument(
            "--status", default=None,
            help="Filter by transcription_status (e.g. approved). Default: all records.",
        )
        parser.add_argument(
            "--count", action="store_true",
            help="Report counts only; write no CSV. Use to verify sync against the server.",
        )
        parser.add_argument(
            "--publish", action="store_true",
            help="Write all records as CSV, CSV.gz and Parquet to downloads/ in media storage for the public bulk download.",
        )

    def handle(self, *args, **options):
        if options["count"]:
            self._report_counts()
            return

        qs = base_queryset()
        if options["publish"] and (options["status"] or options["output"]):
            self.stderr.write("--publish always writes all records to storage; drop --status/--output.")
            sys.exit(2)
        if options["status"]:
            qs = qs.filter(census_record__transcription_status=options["status"])

        if options["publish"]:
            written, with_membership = self._publish(qs)
            target = ", ".join(BULK_FILES.values())
        else:
            fh = open(options["output"], "w", newline="") if options["output"] else sys.stdout
            try:
                written, with_membership = write_rows(qs, [fh])
            finally:
                if fh is not sys.stdout:
                    fh.close()
            target = options["output"] or "stdout"

        self.stderr.write(self.style.SUCCESS(f"Wrote {written} rows -> {target}"))
        self.stderr.write(
            f"  rows with membership data: {with_membership} "
            f"({self._pct(with_membership, written)})"
        )

    def _publish(self, qs):
        """One pass over qs into CSV, gzipped CSV and Parquet temp files, then upload."""
        import pyarrow as pa
        import pyarrow.parquet as pq

        schema = parquet_schema()
        with contextlib.ExitStack() as stack:
            # Binary temp files underneath: S3 uploads need bytes.
            raws = {fmt: stack.enter_context(tempfile.TemporaryFile()) for fmt in BULK_FILES}
            csv_fh = io.TextIOWrapper(raws["csv"], encoding="utf-8", newline="")
            gz_fh = io.TextIOWrapper(
                gzip.GzipFile(fileobj=raws["csv.gz"], mode="wb"), encoding="utf-8", newline=""
            )
            parquet = pq.ParquetWriter(raws["parquet"], schema, compression="zstd")
            rows, batches = [], []

            def flush_rows(final=False):
                if rows:
                    batches.append(pa.RecordBatch.from_pylist(rows, schema=schema))
                    rows.clear()
                if batches and (final or len(batches) >= ROW_GROUP_BATCHES):
                    parquet.write_table(pa.Table.from_batches(batches, schema=schema))
                    batches.clear()

            def on_row(row):
                rows.append(row)
                if len(rows) >= CHUNK:
                    flush_rows()

            written, with_membership = write_rows(qs, [csv_fh, gz_fh], on_row)
            flush_rows(final=True)
            parquet.close()  # writes the footer; leaves the sink open
            csv_fh.flush()
            gz_fh.close()  # writes the gzip trailer; GzipFile leaves raws["csv.gz"] open

            # shortcut: delete-then-save leaves a few-second 404 window; fine for
            # files rebuilt after imports. FileSystemStorage would rename on conflict.
            files = []
            for fmt, name in BULK_FILES.items():
                raw = raws[fmt]
                files.append({"format": fmt, "size_bytes": raw.seek(0, io.SEEK_END)})
                raw.seek(0)
                storages["downloads"].delete(name)
                storages["downloads"].save(name, File(raw, name=name))
        meta = {
            "generated_at": timezone.now().isoformat(timespec="seconds"),
            "row_count": written,
            "files": files,
        }
        storages["downloads"].delete(BULK_META_NAME)
        storages["downloads"].save(BULK_META_NAME, ContentFile(json.dumps(meta)))
        return written, with_membership

    def _report_counts(self):
        from django.db.models import Count

        total = ReligiousBody.objects.count()
        self.stdout.write(f"Total ReligiousBody rows: {total}")
        self.stdout.write("By transcription_status:")
        rows = (
            ReligiousBody.objects.values("census_record__transcription_status")
            .annotate(n=Count("id"))
            .order_by("-n")
        )
        for r in rows:
            self.stdout.write(
                f"  {r['census_record__transcription_status'] or '(none)':<14} {r['n']}"
            )

    @staticmethod
    def _pct(n, total):
        return f"{100 * n / total:.2f}%" if total else "0%"
