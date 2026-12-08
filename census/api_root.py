"""
Custom API views for the census app.
Includes custom API root with detailed endpoint documentation.
"""

from django.views.decorators.cache import cache_page
from drf_spectacular.utils import extend_schema
from rest_framework.decorators import api_view
from rest_framework.response import Response

from .management.commands.export_congregations_csv import BULK_FILES, bulk_metadata
from .models import Denomination, ReligiousBody


@extend_schema(exclude=True)
@cache_page(60 * 60)
@api_view(["GET"])
def api_root(request, format=None):
    """
    Religious Ecologies API Root

    This API provides access to 1926 U.S. Census of Religious Bodies data.
    All endpoints return JSON. Most endpoints support filtering via query parameters.
    """
    # Build base URL from request
    base_url = request.build_absolute_uri("/census/api/")
    bulk = bulk_metadata() or {}
    bulk_sizes = {f["format"]: f["size_bytes"] for f in bulk.get("files", [])}

    return Response(
        {
            "info": {
                "version": "2.0",
                "description": "Religious Ecologies Census Data API",
                "year": "1926",
                "schema": f"{base_url}schema/",
                "docs": f"{base_url}docs/",
                "total_denominations": Denomination.objects.count(),
                "total_congregations": ReligiousBody.objects.count(),
            },
            "bulk_download": {
                "description": "Every congregation record in one file, one row per congregation, all transcription stages; filter on transcription_status for approved records. Parquet keeps column types (nullable integers, string schedule_id)",
                "columns": f"{base_url}docs/#bulk-download",
                "generated_at": bulk.get("generated_at"),
                "row_count": bulk.get("row_count"),
                # size_bytes is null until the file has been published
                "files": {
                    fmt: {
                        "url": f"{base_url}download/religious-bodies.{fmt}",
                        "size_bytes": bulk_sizes.get(fmt),
                    }
                    for fmt in BULK_FILES
                },
            },
            "endpoints": {
                "denominations": {
                    "list": f"{base_url}denominations/",
                    "detail": f"{base_url}denominations/{{id}}/",
                    "families": f"{base_url}denominations/families/",
                    "by_family": f"{base_url}denominations/by_family/?family_relec=Adventist",
                    "description": "Denomination taxonomy and family classifications",
                    "filters": [
                        "family_census",
                        "family_relec",
                        "search",
                        "page",
                        "page_size (integer, maximum 1000)",
                    ],
                },
                "religious_bodies": {
                    "list": f"{base_url}religious-bodies/?page_size=10",
                    "detail": f"{base_url}religious-bodies/{{id}}/",
                    "description": "Individual congregation records with location, denomination, membership, finances, pastors, and candidate transcription runs",
                    "filters": [
                        "denomination (integer, denomination ID)",
                        "family_census (string, census family name)",
                        "family_relec (string, RelEc family name)",
                        "transcription_status (string, e.g. 'approved')",
                        "exclude_families (comma-separated census families to exclude)",
                        "urban_rural (string, 'urban' or 'rural')",
                        "bounds (string, 'south,west,north,east' bounding box)",
                        "has_location (boolean)",
                        "corrected (boolean, latest reconciliation saved a person's correction)",
                        "search (string, name/address/census code)",
                        "page (integer, default page size 100)",
                        "page_size (integer, maximum 5000)",
                        "ordering ('name', 'id', or 'census_record__schedule_id', which sorts as a string; prefix '-' for descending)",
                        "view ('map' for a reduced high-volume response; 'points' for the smallest one)",
                    ],
                    "examples": {
                        "by_family": f"{base_url}religious-bodies/?family_relec=Adventist&page_size=5",
                        "approved_only": f"{base_url}religious-bodies/?transcription_status=approved&page_size=10",
                        "bounding_box": f"{base_url}religious-bodies/?bounds=38,-78,40,-75&page_size=100",
                        "urban_only": f"{base_url}religious-bodies/?urban_rural=urban&page_size=10",
                        "map_data": f"{base_url}religious-bodies/?page_size=5000&view=map",
                        "point_data": f"{base_url}religious-bodies/?page_size=5000&view=points",
                    },
                    "response_notes": {
                        "denominations": "Array of denomination names matched by the current query filters, included alongside pagination metadata",
                        "location_details": "Nested object with lat, lon, city_name, map_name, place_id, county_ahcb, county_name, state_name, address, urban_rural_code (U, U+, R, or null; transcribed from the schedule, so it does not depend on has_location)",
                        "membership_details": "Full membership breakdown including education program data; null values indicate blank fields (not zero)",
                        "finances": "Financial data (expenditures, benevolences, edifice/residence values and debts)",
                        "pastors": "Array of clergy objects (principal pastor first, then assistants) with name, is_assistant, college, theological_seminary, num_other_churches_served, serving_congregation",
                        "num_assistant_pastors": "Raw count of assistant pastors from form field 26 (integer or null)",
                        "respondent": "Person who signed the form: name, title, po_address, date_signed (null if no data)",
                        "processing": "Census Bureau intake metadata: date_received (ISO date), district_stamp, denomination_code_stamp (null if no data)",
                        "marginalia": "Array of {page_location, marginalia_transcription} for handwritten marks on the form (null if none)",
                        "transcriptions": "Array of immutable candidate outputs with a run key, kind, and raw JSON data; agent notes are stored inside data",
                        "reconciliation": "Latest reviewer reconciliation (outcome, corrected, applied_at, edited_fields), or null; the record's own fields hold the saved result",
                        "id": "Stable API key for the congregation; use it for the detail endpoint",
                        "schedule_id": "Schedule number as written on the form (string). Not unique: many schedules share a number. Some carry a letter suffix, such as 7a, which is part of the Census Bureau's own numbering",
                        "record_id": "Unique ID of the census schedule record; the number in urls.self",
                        "has_location": "True when the schedule is matched to a populated place with coordinates. Records without one usually still have county_ahcb, county_name, and state_name",
                        "urls.image": "Direct URL to the original census schedule image in object storage (null if not yet fetched)",
                        "view=map": "Omits transcriptions, reconciliation, pastors, num_assistant_pastors, respondent, processing, and marginalia",
                        "view=points": "Only id, name, record_id, has_location, location_details, denomination_details, and total_members (top-level integer or null)",
                    },
                },
                "denomination_families": {
                    "url": f"{base_url}religious-bodies/denomination_families/",
                    "description": "List of denomination families with counts",
                    "returns": "Census families and RelEc families with denomination/congregation counts",
                },
            },
            "usage_tips": [
                "Always use filters to limit results",
                "For the whole dataset, use bulk_download instead of paging through religious_bodies",
                "Unknown query parameters on list endpoints return 400",
                "Add ?page_size=10 to test queries before running full requests",
                "Use bounds filter for geographic queries",
                "Use transcription_status=approved for verified data only",
            ],
        }
    )
