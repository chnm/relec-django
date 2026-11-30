from datetime import date
from decimal import Decimal

import pytest
from django.urls import reverse

from tests.factories import (
    CensusScheduleFactory,
    ClergyFactory,
    CountyFactory,
    DenominationFactory,
    MembershipFactory,
    PopulatedPlaceFactory,
    ReligiousBodyFactory,
    ScheduleTranscriptionFactory,
    StateFactory,
    TranscriptionRunFactory,
)


@pytest.mark.django_db
def test_religious_body_detail_returns_complete_contract(client):
    state = StateFactory(code="CT", name="Connecticut")
    county = CountyFactory(state=state, name="Hartford", ahcb_id="ct003")
    place = PopulatedPlaceFactory(
        county=county,
        name="Hartford",
        place_id=123,
        lat=41.7658,
        lon=-72.6734,
    )
    denomination = DenominationFactory(
        denomination_id="denom-7",
        name="Test Baptist Convention",
        family_census="Baptist bodies",
        family_relec="Baptist",
    )
    ai = {
        "schedule_fields": {"schedule_id": "CT-7"},
        "ai_notes": "Verified against the image.",
    }
    human = {"schedule_fields": {"schedule_id": "CT-7-H"}}
    schedule = CensusScheduleFactory(
        schedule_id="CT-7",
        resource_id=7007,
        county=county,
        populated_place=place,
        schedule_denomination=denomination,
        transcription_status="approved",
        num_assistant_pastors=1,
        respondent_name="Jane Doe",
        respondent_title="Clerk",
        respondent_po_address="Hartford, CT",
        respondent_date_signed=date(1926, 5, 1),
        date_received=date(1926, 5, 10),
        district_stamp="7",
        denomination_code_stamp="B-12",
        marginalia=[{"page_location": "top", "marginalia_transcription": "Copy"}],
    )
    ScheduleTranscriptionFactory(
        census_schedule=schedule,
        run=TranscriptionRunFactory(
            key="human-snapshot",
            kind="human_snapshot",
        ),
        data=human,
    )
    ScheduleTranscriptionFactory(
        census_schedule=schedule,
        run=TranscriptionRunFactory(
            key="sonnet-high-2026-08-26",
            kind="agent",
        ),
        data=ai,
    )
    body = ReligiousBodyFactory(
        census_record=schedule,
        denomination=denomination,
        name="First Test Baptist Church",
        census_code="B-12",
        division="Northern",
        address="1 Main Street",
        urban_rural_code="Urban",
        num_edifices=2,
        has_pastors_residence=True,
        expenses=Decimal("1200.50"),
        benevolences=Decimal("300.25"),
        total_expenditures=Decimal("1500.75"),
        edifice_value=Decimal("25000.00"),
        edifice_debt=Decimal("5000.00"),
        residence_value=Decimal("8000.00"),
        residence_debt=Decimal("1000.00"),
    )
    MembershipFactory(
        census_record=schedule,
        religious_body=body,
        male_members=40,
        female_members=60,
        total_members_by_sex=100,
        members_under_13=20,
        members_13_and_older=80,
        total_members_by_age=100,
        sunday_school_num_officers_teachers=5,
        sunday_school_num_scholars=30,
        vbs_num_officers_teachers=4,
        vbs_num_scholars=25,
        weekday_num_officers_teachers=3,
        weekday_num_scholars=20,
        parochial_num_administrators=1,
        parochial_num_elementary_teachers=6,
        parochial_num_secondary_teachers=2,
        parochial_num_elementary_scholars=50,
        parochial_num_secondary_scholars=15,
    )
    ClergyFactory(
        census_schedule=schedule,
        name="Rev. Example",
        college="Example College",
        theological_seminary="Example Seminary",
        num_other_churches_served=1,
        serving_congregation=True,
    )

    response = client.get(reverse("religiousbody-detail", args=[body.pk]))

    assert response.status_code == 200
    assert response.json() == {
        "id": body.pk,
        "name": "First Test Baptist Church",
        "census_code": "B-12",
        "division": "Northern",
        "schedule_id": "CT-7",
        "record_id": 7007,
        "transcriptions": [
            {
                "key": "human-snapshot",
                "kind": "human_snapshot",
                "data": human,
            },
            {
                "key": "sonnet-high-2026-08-26",
                "kind": "agent",
                "data": ai,
            },
        ],
        "reconciliation": None,
        "has_location": True,
        "location_details": {
            "lat": 41.7658,
            "lon": -72.6734,
            "city_name": "Hartford",
            "map_name": "Hartford",
            "place_id": 123,
            "county_ahcb": "ct003",
            "county_name": "Hartford",
            "state_name": "CT",
            "address": "1 Main Street",
            "urban_rural_code": "U",
        },
        "denomination_details": {
            "id": denomination.pk,
            "denomination_id": "denom-7",
            "name": "Test Baptist Convention",
            "family_census": "Baptist bodies",
            "family_relec": "Baptist",
        },
        "membership_details": {
            "male_members": 40,
            "female_members": 60,
            "total_members": 100,
            "members_under_13": 20,
            "members_13_and_older": 80,
            "total_by_age": 100,
            "sunday_school_num_officers_teachers": 5,
            "sunday_school_num_scholars": 30,
            "vbs_num_officers_teachers": 4,
            "vbs_num_scholars": 25,
            "weekday_num_officers_teachers": 3,
            "weekday_num_scholars": 20,
            "parochial_num_administrators": 1,
            "parochial_num_elementary_teachers": 6,
            "parochial_num_secondary_teachers": 2,
            "parochial_num_elementary_scholars": 50,
            "parochial_num_secondary_scholars": 15,
        },
        "num_edifices": 2,
        "has_pastors_residence": True,
        "finances": {
            "expenditures": 1200.5,
            "benevolences": 300.25,
            "total_expenditures": 1500.75,
            "edifice_value": 25000.0,
            "edifice_debt": 5000.0,
            "residence_value": 8000.0,
            "residence_debt": 1000.0,
        },
        "pastors": [
            {
                "name": "Rev. Example",
                "is_assistant": False,
                "college": "Example College",
                "theological_seminary": "Example Seminary",
                "num_other_churches_served": 1,
                "serving_congregation": True,
            }
        ],
        "num_assistant_pastors": 1,
        "respondent": {
            "name": "Jane Doe",
            "title": "Clerk",
            "po_address": "Hartford, CT",
            "date_signed": "1926-05-01",
        },
        "processing": {
            "date_received": "1926-05-10",
            "district_stamp": "7",
            "denomination_code_stamp": "B-12",
        },
        "marginalia": [{"page_location": "top", "marginalia_transcription": "Copy"}],
        "urls": {
            "self": "http://testserver/census/record/7007/",
            "image": None,
            "family_census": "http://testserver/census/browser/?family=Baptist bodies",
            "family_relec": (
                "http://testserver/census/browser/?family=Baptist"
                f"&denomination={denomination.pk}"
            ),
        },
    }


@pytest.mark.django_db
def test_religious_body_filters_return_only_matching_records(client):
    state = StateFactory(code="VA", name="Virginia")
    county = CountyFactory(state=state, name="Fairfax")
    in_bounds = PopulatedPlaceFactory(
        county=county,
        name="Falls Church",
        place_id=10,
        lat=38.88,
        lon=-77.17,
    )
    out_bounds = PopulatedPlaceFactory(
        county=county,
        name="Remote City",
        place_id=11,
        lat=45.0,
        lon=-90.0,
    )
    baptist = DenominationFactory(
        name="Baptist Match",
        family_census="Baptist bodies",
        family_relec="Baptist",
    )
    methodist = DenominationFactory(
        name="Methodist Decoy",
        family_census="Methodist bodies",
        family_relec="Methodist",
    )
    target = ReligiousBodyFactory(
        census_record=CensusScheduleFactory(
            county=county,
            populated_place=in_bounds,
            schedule_denomination=baptist,
            transcription_status="approved",
        ),
        denomination=baptist,
        name="Alpha Target Church",
        address="123 Match Street",
        census_code="MATCH-1",
        urban_rural_code="U +",  # normalized to U+, still urban
    )
    decoy = ReligiousBodyFactory(
        census_record=CensusScheduleFactory(
            county=county,
            populated_place=out_bounds,
            schedule_denomination=methodist,
            transcription_status="needs_review",
        ),
        denomination=methodist,
        name="Zulu Decoy Church",
        address="999 Other Avenue",
        census_code="OTHER-1",
        urban_rural_code="Rural",
    )
    no_location = ReligiousBodyFactory(
        census_record=CensusScheduleFactory(
            county=county,
            populated_place=None,
            schedule_denomination=methodist,
        ),
        denomination=methodist,
        name="No Location Church",
    )

    cases = [
        ({"denomination": baptist.pk}, {target.pk}),
        ({"family_census": "Baptist bodies"}, {target.pk}),
        ({"family_relec": "Baptist"}, {target.pk}),
        ({"transcription_status": "approved"}, {target.pk}),
        ({"exclude_families": "Methodist bodies"}, {target.pk}),
        ({"urban_rural": "urban"}, {target.pk}),
        ({"urban_rural": "rural"}, {decoy.pk}),
        ({"bounds": "38,-78,40,-75"}, {target.pk}),
        ({"has_location": "false"}, {no_location.pk}),
        ({"search": "Match Street"}, {target.pk}),
        ({"search": "MATCH-1"}, {target.pk}),
    ]

    for params, expected_ids in cases:
        response = client.get(reverse("religiousbody-list"), params)
        assert response.status_code == 200
        assert {item["id"] for item in response.json()["results"]} == expected_ids


@pytest.mark.django_db
def test_religious_body_pagination_ordering_and_map_contract(client):
    zulu = ReligiousBodyFactory(name="Zulu Church")
    alpha = ReligiousBodyFactory(name="Alpha Church")
    ReligiousBodyFactory(name="Middle Church")

    first_page = client.get(
        reverse("religiousbody-list"),
        {"ordering": "name", "page_size": 2},
    ).json()
    second_page = client.get(
        reverse("religiousbody-list"),
        {"ordering": "name", "page_size": 2, "page": 2},
    ).json()

    assert first_page["count"] == 3
    assert [item["name"] for item in first_page["results"]] == [
        "Alpha Church",
        "Middle Church",
    ]
    assert [item["name"] for item in second_page["results"]] == ["Zulu Church"]

    map_result = client.get(
        reverse("religiousbody-detail", args=[alpha.pk]),
        {"view": "map"},
    ).json()
    assert set(map_result) == {
        "id",
        "name",
        "census_code",
        "division",
        "schedule_id",
        "record_id",
        "has_location",
        "location_details",
        "denomination_details",
        "membership_details",
        "num_edifices",
        "has_pastors_residence",
        "finances",
        "urls",
    }
    assert zulu.pk != alpha.pk


@pytest.mark.django_db
def test_denomination_list_detail_filter_search_and_pagination(client):
    baptist = DenominationFactory(
        denomination_id="B1",
        name="Alpha Baptist",
        family_census="Baptist bodies",
        family_relec="Baptist",
    )
    DenominationFactory(
        denomination_id="M1",
        name="Zulu Methodist",
        family_census="Methodist bodies",
        family_relec="Methodist",
    )

    filtered = client.get(
        reverse("denomination-list"),
        {"family_relec": "Baptist"},
    ).json()
    searched = client.get(
        reverse("denomination-list"),
        {"search": "Alpha"},
    ).json()
    detail = client.get(reverse("denomination-detail", args=[baptist.pk]))

    assert filtered["count"] == 1
    assert filtered["results"][0]["id"] == baptist.pk
    assert searched["count"] == 1
    assert detail.status_code == 200
    assert detail.json() == {
        "id": baptist.pk,
        "denomination_id": "B1",
        "name": "Alpha Baptist",
        "family_census": "Baptist bodies",
        "family_relec": "Baptist",
    }


@pytest.mark.django_db
def test_list_endpoints_reject_unknown_params_and_page_stably(client):
    DenominationFactory.create_batch(3)
    for body in ReligiousBodyFactory.create_batch(3):
        body.census_record.schedule_id = "1"
        body.census_record.save()

    for name in ("religiousbody-list", "denomination-list"):
        response = client.get(reverse(name), {"famly_relec": "Baptist"})
        assert response.status_code == 400
        assert "famly_relec" in response.json()
        # The site maps send "_" as a cache-buster.
        assert client.get(reverse(name), {"_": "1"}).status_code == 200

    denominations = client.get(reverse("denomination-list"), {"page_size": 2}).json()
    assert len(denominations["results"]) == 2

    # Identical schedule_ids still page in a fixed order.
    ids = [
        client.get(
            reverse("religiousbody-list"), {"page_size": 1, "page": page}
        ).json()["results"][0]["id"]
        for page in (1, 2, 3)
    ]
    assert ids == sorted(ids)


def _strict_json_schema(node):
    """OpenAPI 3.0 schema -> JSON Schema: nullable becomes a null branch, and
    objects reject fields the schema doesn't document."""
    if isinstance(node, list):
        return [_strict_json_schema(item) for item in node]
    if not isinstance(node, dict):
        return node
    out = {
        key: _strict_json_schema(value)
        for key, value in node.items()
        if key not in ("nullable", "readOnly")
    }
    if "properties" in node:
        out["additionalProperties"] = False
    if node.get("nullable"):
        out = {"anyOf": [out, {"type": "null"}]}
    return out


@pytest.mark.django_db
def test_schema_is_valid_openapi_and_documents_params_and_views(client):
    from drf_spectacular.validation import validate_schema

    response = client.get(reverse("census-api-schema"))

    assert response.status_code == 200
    assert response["Content-Type"].startswith("application/vnd.oai.openapi+json")
    schema = response.json()
    validate_schema(schema)
    assert schema["openapi"].startswith("3.")
    assert set(schema["paths"]) == {
        "/census/api/denominations/",
        "/census/api/denominations/{id}/",
        "/census/api/denominations/by_family/",
        "/census/api/denominations/families/",
        "/census/api/religious-bodies/",
        "/census/api/religious-bodies/{id}/",
        "/census/api/religious-bodies/denomination_families/",
    }
    bodies = schema["paths"]["/census/api/religious-bodies/"]["get"]
    params = {p["name"]: p for p in bodies["parameters"]}
    from census.filters import ReligiousBodyFilter

    assert set(ReligiousBodyFilter.base_filters) | {
        "page",
        "page_size",
        "ordering",
        "search",
        "view",
    } == set(params)
    assert all(p.get("description") for p in params.values())
    assert params["view"]["schema"]["enum"] == ["map", "points"]
    assert params["page_size"]["schema"]["maximum"] == 5000
    assert params["has_location"]["schema"]["type"] == "boolean"
    assert "approved" in params["transcription_status"]["schema"]["enum"]
    assert "-name" in params["ordering"]["schema"]["enum"]
    assert "400" in bodies["responses"]
    denominations = schema["paths"]["/census/api/denominations/"]["get"]
    assert "400" in denominations["responses"]
    assert {p["name"]: p for p in denominations["parameters"]}["page_size"]["schema"][
        "maximum"
    ] == 1000
    components = schema["components"]["schemas"]
    assert (
        "denominations" in components["PaginatedReligiousBodyAnyViewList"]["required"]
    )
    assert {
        r["$ref"].rsplit("/", 1)[1] for r in components["ReligiousBodyAnyView"]["anyOf"]
    } == {
        "ReligiousBody",
        "ReligiousBodyMap",
        "ReligiousBodyPoints",
    }
    # Method fields carry real types, and every field says where it comes from.
    full = components["ReligiousBody"]["properties"]
    assert full["location_details"]["allOf"][0]["$ref"].endswith("/LocationDetails")
    assert full["finances"]["allOf"][0]["$ref"].endswith("/Finances")
    assert full["pastors"]["items"]["$ref"].endswith("/Clergy")
    assert full["has_location"]["type"] == "boolean"
    assert full["schedule_id"]["type"] == "string"
    for name in (
        "ReligiousBody",
        "ReligiousBodyPoints",
        "LocationDetails",
        "Membership",
    ):
        for field, prop in components[name]["properties"].items():
            assert prop["description"].split(":")[0] in (
                "Transcribed",
                "Derived",
                "Linked",
                "Identifier",
            ), (name, field)


@pytest.mark.django_db
def test_live_responses_match_the_schema(client):
    import jsonschema

    schema = client.get(reverse("census-api-schema")).json()
    components = _strict_json_schema(schema["components"])

    def check(response, component=None, path=None):
        assert response.status_code == 200
        if component:
            target = {"$ref": f"#/components/schemas/{component}"}
        else:
            target = _strict_json_schema(
                schema["paths"][path]["get"]["responses"]["200"]["content"][
                    "application/json"
                ]["schema"]
            )
        jsonschema.validate(response.json(), {**target, "components": components})

    # One record as full as the API gets, one as empty as it gets.
    schedule = CensusScheduleFactory(
        respondent_name="Jane Doe",
        respondent_date_signed="1926",
        date_received=date(1926, 5, 10),
        marginalia=[{"page_location": "top", "marginalia_transcription": "Copy"}],
    )
    body = ReligiousBodyFactory(
        census_record=schedule, expenses=Decimal("12.50"), urban_rural_code="U+"
    )
    MembershipFactory(census_record=schedule, religious_body=body)
    ClergyFactory(census_schedule=schedule)
    ScheduleTranscriptionFactory(census_schedule=schedule, data={"any": ["json"]})
    from tests.test_api import _reconcile

    _reconcile(schedule, "mixed", overrides=["name"])
    ReligiousBodyFactory(
        census_record=CensusScheduleFactory(populated_place=None),
        denomination=None,
        name=None,
    )

    url = reverse("religiousbody-list")
    for view, component in (
        (None, "ReligiousBody"),
        ("map", "ReligiousBodyMap"),
        ("points", "ReligiousBodyPoints"),
    ):
        params = {"view": view} if view else {}
        page = client.get(url, params)
        check(page, path="/census/api/religious-bodies/")
        assert len(page.json()["results"]) == 2
        for record in page.json()["results"]:
            jsonschema.validate(
                record,
                {"$ref": f"#/components/schemas/{component}", "components": components},
            )
        check(
            client.get(reverse("religiousbody-detail", args=[body.id]), params),
            component=component,
        )

    check(client.get(reverse("denomination-list")), path="/census/api/denominations/")
    for name, path in (
        ("denomination-families", "/census/api/denominations/families/"),
        ("denomination-by-family", "/census/api/denominations/by_family/"),
        (
            "religiousbody-denomination-families",
            "/census/api/religious-bodies/denomination_families/",
        ),
    ):
        check(client.get(reverse(name)), path=path)
