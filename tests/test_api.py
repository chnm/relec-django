import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.urls import reverse

from census.models import Denomination, ReligiousBody, ScheduleReconciliation
from tests.factories import (
    CensusScheduleFactory,
    ClergyFactory,
    DenominationFactory,
    MembershipFactory,
    ReligiousBodyFactory,
    ScheduleTranscriptionFactory,
    TranscriptionRunFactory,
)


@pytest.mark.django_db
def test_religious_body_list_uses_bounded_queries(client):
    for _ in range(12):
        schedule = CensusScheduleFactory()
        body = ReligiousBodyFactory(census_record=schedule)
        MembershipFactory(census_record=schedule, religious_body=body)
        ClergyFactory(census_schedule=schedule)

    with CaptureQueriesContext(connection) as queries:
        response = client.get(reverse("religiousbody-list"), {"page_size": 100})

    assert response.status_code == 200
    assert len(queries) <= 7


@pytest.mark.django_db
def test_religious_body_list_preserves_nested_response(client):
    agent_transcription = {
        "schedule_fields": {"schedule_id": "AI-123"},
        "religious_bodies": [{"name": "AI Church"}],
        "clergy": [],
        "ai_notes": "The total is difficult to read.",
    }
    human_transcription = {
        "schedule_fields": {"schedule_id": "HUMAN-123"},
        "religious_bodies": [{"name": "Human Church"}],
        "clergy": [],
    }
    schedule = CensusScheduleFactory()
    human_run = TranscriptionRunFactory(
        key="human-snapshot",
        kind="human_snapshot",
    )
    agent_run = TranscriptionRunFactory(
        key="walter-gemini-2026-08-26",
        kind="agent",
    )
    ScheduleTranscriptionFactory(
        census_schedule=schedule,
        run=human_run,
        data=human_transcription,
    )
    ScheduleTranscriptionFactory(
        census_schedule=schedule,
        run=agent_run,
        data=agent_transcription,
    )
    body = ReligiousBodyFactory(census_record=schedule)
    MembershipFactory(
        census_record=schedule,
        religious_body=body,
        total_members_by_sex=125,
    )
    ClergyFactory(census_schedule=schedule, name="Rev. Example")

    response = client.get(reverse("religiousbody-list"))

    result = response.json()["results"][0]
    assert result["membership_details"]["total_members"] == 125
    assert result["pastors"][0]["name"] == "Rev. Example"
    assert result["transcriptions"] == [
        {
            "key": "human-snapshot",
            "kind": "human_snapshot",
            "data": human_transcription,
        },
        {
            "key": "walter-gemini-2026-08-26",
            "kind": "agent",
            "data": agent_transcription,
        },
    ]
    assert "transcription_status" not in result
    assert "ai_transcription" not in result
    assert "human_transcription" not in result
    assert "transcription" not in result


@pytest.mark.django_db
def test_religious_body_transcriptions_are_empty_when_unavailable(client):
    ReligiousBodyFactory(census_record=CensusScheduleFactory())

    response = client.get(reverse("religiousbody-list"))

    result = response.json()["results"][0]
    assert result["transcriptions"] == []


def _reconcile(schedule, outcome, overrides=()):
    return ScheduleReconciliation.objects.create(
        census_schedule=schedule,
        outcome=outcome,
        canonical_before={},
        canonical_after={},
        before_fingerprint="before",
        after_fingerprint="after",
        decisions={"reviewer_overrides": [{"field": f} for f in overrides]},
    )


@pytest.mark.django_db
def test_religious_body_reports_latest_reconciliation_and_corrected_filter(client):
    untouched = ReligiousBodyFactory(census_record=CensusScheduleFactory())
    corrected = ReligiousBodyFactory(census_record=CensusScheduleFactory())
    _reconcile(
        corrected.census_record,
        ScheduleReconciliation.Outcome.MIXED,
        overrides=["schedule.respondent_name"],
    )
    rolled_back = ReligiousBodyFactory(census_record=CensusScheduleFactory())
    _reconcile(rolled_back.census_record, ScheduleReconciliation.Outcome.MIXED)
    _reconcile(rolled_back.census_record, ScheduleReconciliation.Outcome.ROLLED_BACK)

    results = {
        r["id"]: r["reconciliation"]
        for r in client.get(reverse("religiousbody-list")).json()["results"]
    }
    assert results[untouched.pk] is None
    assert results[corrected.pk]["outcome"] == "mixed"
    assert results[corrected.pk]["corrected"] is True
    assert "reviewer" not in results[corrected.pk]
    assert results[corrected.pk]["edited_fields"] == ["schedule.respondent_name"]
    assert results[rolled_back.pk]["outcome"] == "rolled_back"
    assert results[rolled_back.pk]["corrected"] is False

    def ids(value):
        response = client.get(reverse("religiousbody-list"), {"corrected": value})
        return {r["id"] for r in response.json()["results"]}

    assert ids("true") == {corrected.pk}
    assert ids("false") == {untouched.pk, rolled_back.pk}


@pytest.mark.django_db
def test_map_view_uses_smaller_payload_and_fewer_queries(client):
    schedule = CensusScheduleFactory()
    body = ReligiousBodyFactory(census_record=schedule)
    MembershipFactory(census_record=schedule, religious_body=body)
    ClergyFactory(census_schedule=schedule)

    with CaptureQueriesContext(connection) as queries:
        response = client.get(
            reverse("religiousbody-list"),
            {"page_size": 5000, "view": "map"},
        )

    result = response.json()["results"][0]
    assert response.status_code == 200
    assert len(queries) <= 5
    assert "location_details" in result
    assert "membership_details" in result
    assert "pastors" not in result
    assert "transcriptions" not in result
    assert "reconciliation" not in result

    with CaptureQueriesContext(connection) as queries:
        points = client.get(reverse("religiousbody-list"), {"view": "points"}).json()[
            "results"
        ][0]
    assert len(queries) <= 5
    assert set(points) == {
        "id",
        "name",
        "record_id",
        "has_location",
        "location_details",
        "denomination_details",
        "total_members",
    }
    assert points["total_members"] == result["membership_details"]["total_members"]


@pytest.mark.django_db
def test_family_filter_combines_body_and_schedule_denominations(client):
    family = "Shared Family"
    other = DenominationFactory(family_relec="Other Family")
    direct_match = ReligiousBodyFactory(
        denomination=DenominationFactory(family_relec=family)
    )
    schedule_match = ReligiousBodyFactory(
        denomination=other,
        census_record=CensusScheduleFactory(
            schedule_denomination=DenominationFactory(family_relec=family)
        ),
    )
    ReligiousBodyFactory(denomination=other)

    response = client.get(
        reverse("religiousbody-list"),
        {"family_relec": family},
    )

    assert response.status_code == 200
    assert {result["id"] for result in response.json()["results"]} == {
        direct_match.id,
        schedule_match.id,
    }


@pytest.mark.django_db
def test_denomination_by_family_uses_relec_family(client):
    matching = DenominationFactory(family_relec="Baptist")
    other = DenominationFactory(family_relec="Methodist")
    ReligiousBodyFactory(denomination=matching)
    ReligiousBodyFactory(denomination=other)

    response = client.get(
        reverse("denomination-by-family"),
        {"family_relec": "Baptist"},
    )

    assert response.status_code == 200
    assert [result["id"] for result in response.json()] == [matching.id]


@pytest.mark.django_db
def test_denomination_families_returns_counted_objects(client):
    denomination = DenominationFactory(
        family_census="Baptist bodies",
        family_relec="Baptist",
    )
    ReligiousBodyFactory(denomination=denomination)

    response = client.get(reverse("denomination-families"))

    assert response.status_code == 200
    data = response.json()
    assert data["census_families"] == [{"name": "Baptist bodies", "count": 1}]
    assert data["relec_families"] == [{"name": "Baptist", "count": 1}]


@pytest.mark.django_db
def test_api_root_uses_live_totals_and_documents_current_filters(client):
    denomination = DenominationFactory()
    ReligiousBodyFactory(denomination=denomination)

    response = client.get(reverse("census-api-root"))

    assert response.status_code == 200
    data = response.json()
    assert data["info"]["total_denominations"] == Denomination.objects.count()
    assert data["info"]["total_congregations"] == ReligiousBody.objects.count()
    assert "family_relec=Adventist" in data["endpoints"]["denominations"]["by_family"]
    filters = data["endpoints"]["religious_bodies"]["filters"]
    assert "has_location (boolean)" in filters
    assert "page (integer, default page size 100)" in filters
    response_notes = data["endpoints"]["religious_bodies"]["response_notes"]
    assert "transcriptions" in response_notes
    assert "ai_transcription" not in response_notes
    assert "human_transcription" not in response_notes


@pytest.mark.django_db
def test_api_documentation_describes_current_contract(client):
    response = client.get(reverse("api_documentation"))

    assert response.status_code == 200
    content = response.content.decode()
    assert "denominations/by_family/?family_relec=Baptist" in content
    assert "denominations/by_family/?family_census=" not in content
    assert '<span class="param-name">has_location</span>' in content
    assert '<span class="param-name">ordering</span>' in content
    assert '"pastors": [{' in content
    assert '"transcriptions": [' in content


@pytest.mark.django_db
def test_api_documentation_has_field_reference_matching_schema(client):
    content = client.get(reverse("api_documentation")).content.decode()

    assert 'id="field-reference"' in content
    assert "/census/api/schema/" in content
    # Nested fields get their own rows, with type, provenance, and views.
    row = content.split('id="field-location_detailsurban_rural_code"')[1].split(
        "</tr>"
    )[0]
    assert ">location_details</span>.<wbr><span class=\"param-name\">urban_rural_code<" in row
    assert "<td>Transcribed</td>" in row
    assert "<td>full, map, points</td>" in row
    assert "<td>yes</td>" in row
    assert 'id="field-pastorsname"' in content
    assert 'id="field-total_members"' in content
    row = content.split('id="field-transcriptions"')[1].split("</tr>")[0]
    assert "<td>full</td>" in row


@pytest.mark.django_db
def test_api_root_links_to_schema(client):
    info = client.get(reverse("census-api-root")).json()["info"]

    assert info["schema"].endswith("/census/api/schema/")
    assert client.get(info["schema"]).status_code == 200
