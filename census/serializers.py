"""Census API serializers.

Every field's help_text starts with its provenance: "Transcribed" (read off
the schedule), "Derived" (computed from other data), "Linked" (from a matched
place, county, denomination, or transcription run), or "Identifier". The
OpenAPI schema and the field reference on the API docs page both read it.
"""

from drf_spectacular.utils import extend_schema_field
from rest_framework import serializers

from .models import (
    Clergy,
    Denomination,
    Membership,
    ReligiousBody,
    ScheduleReconciliation,
    ScheduleTranscription,
    TranscriptionRun,
)

# Transcribed values: null means blank or illegible on the schedule, not zero.
BLANK = " Null when blank or illegible on the schedule, not zero."


def _float_or_none(help_text):
    return serializers.FloatField(allow_null=True, help_text=help_text)


def _str_or_none(help_text):
    return serializers.CharField(allow_null=True, help_text=help_text)


class DenominationSerializer(serializers.ModelSerializer):
    class Meta:
        model = Denomination
        fields = ["id", "denomination_id", "name", "family_census", "family_relec"]
        read_only_fields = fields
        extra_kwargs = {
            "id": {
                "help_text": "Identifier: Denomination key; use it with the denomination filter and denominations/{id}/."
            },
            "denomination_id": {
                "help_text": "Identifier: Denomination code in the form of the Census Bureau's denomination code stamp, e.g. '0-0-0'; shared with the Omeka and data.chnm.org datasets."
            },
            "name": {
                "help_text": "Linked: Denomination name as the 1926 census reports it."
            },
            "family_census": {
                "help_text": "Linked: Denomination family as the 1926 census groups it, e.g. 'Baptist bodies'."
            },
            "family_relec": {
                "help_text": "Linked: Denomination family as Religious Ecologies groups it, e.g. 'Baptist'."
            },
        }


class LocationDetailsSerializer(serializers.Serializer):
    lat = _float_or_none(
        "Linked: Latitude of the matched populated place. Null when has_location is false."
    )
    lon = _float_or_none(
        "Linked: Longitude of the matched populated place. Null when has_location is false."
    )
    city_name = _str_or_none("Linked: Name of the matched populated place.")
    map_name = _str_or_none("Linked: Same as city_name; kept for the site's maps.")
    place_id = serializers.IntegerField(
        allow_null=True,
        help_text="Identifier: Apiary ID of the matched populated place.",
    )
    county_ahcb = _str_or_none(
        "Linked: Atlas of Historical County Boundaries ID of the schedule's county. Usually present even when has_location is false."
    )
    county_name = _str_or_none("Linked: Name of the schedule's county.")
    state_name = _str_or_none(
        "Linked: Two-letter postal code of the county's state, e.g. 'CT' (not the full name)."
    )
    address = _str_or_none(
        "Transcribed: Street address of the church as written on the schedule."
    )
    urban_rural_code = _str_or_none(
        "Transcribed: Urban/rural code written on the schedule: 'U' (urban), 'U+' (urban), or 'R' (rural). Independent of has_location."
    )


class FinancesSerializer(serializers.Serializer):
    expenditures = _float_or_none(
        "Transcribed: Expenses for the year, in dollars (form question 13)." + BLANK
    )
    benevolences = _float_or_none(
        "Transcribed: Benevolences, in dollars (form question 14)." + BLANK
    )
    total_expenditures = _float_or_none(
        "Transcribed: Total annual expenditures, in dollars (form question 15)." + BLANK
    )
    edifice_value = _float_or_none(
        "Transcribed: Value of church edifices, in dollars (form question 8)." + BLANK
    )
    edifice_debt = _float_or_none(
        "Transcribed: Debt on church edifices, in dollars (form question 9)." + BLANK
    )
    residence_value = _float_or_none(
        "Transcribed: Value of the pastor's residence, in dollars (form question 11)."
        + BLANK
    )
    residence_debt = _float_or_none(
        "Transcribed: Debt on the pastor's residence, in dollars (form question 12)."
        + BLANK
    )


class UrlsSerializer(serializers.Serializer):
    self = serializers.URLField(
        allow_null=True,
        help_text="Derived: Public page for the schedule, /census/record/{record_id}/.",
    )
    image = serializers.URLField(
        allow_null=True,
        help_text="Linked: Original schedule image in object storage. Null if not yet fetched.",
    )
    family_census = serializers.URLField(
        allow_null=True,
        help_text="Derived: Data browser filtered to the denomination's census family.",
    )
    family_relec = serializers.URLField(
        allow_null=True,
        help_text="Derived: Data browser filtered to the denomination's RelEc family and denomination.",
    )


class RespondentSerializer(serializers.Serializer):
    name = _str_or_none(
        "Transcribed: Signature of the person furnishing the information."
    )
    title = _str_or_none(
        "Transcribed: Official title of the respondent, e.g. Pastor or Clerk."
    )
    po_address = _str_or_none("Transcribed: Respondent's post-office address.")
    date_signed = _str_or_none(
        "Transcribed: Date signed, YYYY-MM-DD, or YYYY when only the year is legible."
    )


class ProcessingSerializer(serializers.Serializer):
    date_received = serializers.DateField(
        allow_null=True,
        help_text="Transcribed: Date the Census Bureau received the schedule, from its receipt stamp.",
    )
    district_stamp = _str_or_none(
        "Transcribed: Census Bureau district stamp, e.g. 'Denver, D'."
    )
    denomination_code_stamp = _str_or_none(
        "Transcribed: Census Bureau denomination code stamp, e.g. '0-1-3'."
    )


class MarginaliaSerializer(serializers.Serializer):
    page_location = serializers.CharField(
        help_text="Transcribed: Where on the schedule the mark appears."
    )
    marginalia_transcription = serializers.CharField(
        help_text="Transcribed: Text of the handwritten mark."
    )


class FamilyCountSerializer(serializers.Serializer):
    name = serializers.CharField()
    count = serializers.IntegerField(
        help_text="Denominations in the family with at least one located congregation."
    )


class DenominationFamiliesSerializer(serializers.Serializer):
    census_families = FamilyCountSerializer(many=True)
    relec_families = FamilyCountSerializer(many=True)


class FamilyStatsSerializer(serializers.Serializer):
    name = serializers.CharField()
    denominations = serializers.IntegerField(help_text="Denominations in the family.")
    congregations = serializers.IntegerField(
        help_text="Congregations linked to a populated place."
    )
    total_congregations = serializers.IntegerField(
        help_text="All congregations in the family."
    )
    has_location_data = serializers.BooleanField(
        help_text="True when congregations is above zero."
    )


class FamilyStatsListSerializer(serializers.Serializer):
    census_families = FamilyStatsSerializer(many=True)
    relec_families = FamilyStatsSerializer(many=True)


class MembershipSerializer(serializers.ModelSerializer):
    total_members = serializers.IntegerField(
        source="total_members_by_sex",
        read_only=True,
        allow_null=True,
        help_text="Transcribed: Total members by sex (form question 3)." + BLANK,
    )
    total_by_age = serializers.IntegerField(
        source="total_members_by_age",
        read_only=True,
        allow_null=True,
        help_text="Transcribed: Total members by age (form question 6)." + BLANK,
    )

    class Meta:
        model = Membership
        fields = [
            "male_members",
            "female_members",
            "total_members",
            "members_under_13",
            "members_13_and_older",
            "total_by_age",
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
        read_only_fields = fields
        extra_kwargs = {
            "male_members": {
                "help_text": "Transcribed: Male members (form question 1)." + BLANK
            },
            "female_members": {
                "help_text": "Transcribed: Female members (form question 2)." + BLANK
            },
            "members_under_13": {
                "help_text": "Transcribed: Members under 13 years of age (form question 4)."
                + BLANK
            },
            "members_13_and_older": {
                "help_text": "Transcribed: Members 13 years of age and over (form question 5)."
                + BLANK
            },
            "sunday_school_num_officers_teachers": {
                "help_text": "Transcribed: Sunday school officers and teachers (form question 16)."
                + BLANK
            },
            "sunday_school_num_scholars": {
                "help_text": "Transcribed: Sunday school scholars (form question 17)."
                + BLANK
            },
            "vbs_num_officers_teachers": {
                "help_text": "Transcribed: Vacation Bible school officers and teachers (form question 18)."
                + BLANK
            },
            "vbs_num_scholars": {
                "help_text": "Transcribed: Vacation Bible school scholars (form question 19)."
                + BLANK
            },
            "weekday_num_officers_teachers": {
                "help_text": "Transcribed: Week-day religious school officers and teachers (form question 20)."
                + BLANK
            },
            "weekday_num_scholars": {
                "help_text": "Transcribed: Week-day religious school scholars (form question 21)."
                + BLANK
            },
            "parochial_num_administrators": {
                "help_text": "Transcribed: Parochial school administrators (form question 22)."
                + BLANK
            },
            "parochial_num_elementary_teachers": {
                "help_text": "Transcribed: Parochial elementary teachers (form question 23a)."
                + BLANK
            },
            "parochial_num_secondary_teachers": {
                "help_text": "Transcribed: Parochial secondary teachers (form question 23b)."
                + BLANK
            },
            "parochial_num_elementary_scholars": {
                "help_text": "Transcribed: Parochial elementary scholars (form question 24a)."
                + BLANK
            },
            "parochial_num_secondary_scholars": {
                "help_text": "Transcribed: Parochial secondary scholars (form question 24b)."
                + BLANK
            },
        }


class ClergySerializer(serializers.ModelSerializer):
    class Meta:
        model = Clergy
        fields = [
            "name",
            "is_assistant",
            "college",
            "theological_seminary",
            "num_other_churches_served",
            "serving_congregation",
        ]
        read_only_fields = fields
        extra_kwargs = {
            "name": {"help_text": "Transcribed: Pastor's name (form question 25)."},
            "is_assistant": {
                "help_text": "Transcribed: True for an assistant pastor, false for the principal pastor."
            },
            "college": {
                "help_text": "Transcribed: College the pastor attended (form question 28)."
            },
            "theological_seminary": {
                "help_text": "Transcribed: Theological seminary the pastor attended (form question 29)."
            },
            "num_other_churches_served": {
                "help_text": "Transcribed: Number of other churches the pastor serves (form question 27)."
            },
            "serving_congregation": {
                "help_text": "Transcribed: Whether the pastor is serving this congregation."
            },
        }


class ScheduleTranscriptionSerializer(serializers.ModelSerializer):
    key = serializers.CharField(
        source="run.key",
        read_only=True,
        help_text="Identifier: Key of the transcription run, e.g. walter-gemini-2026-08-26.",
    )
    kind = serializers.ChoiceField(
        source="run.kind",
        choices=TranscriptionRun.KIND_CHOICES,
        read_only=True,
        help_text="Linked: Kind of run: human_snapshot or agent.",
    )

    class Meta:
        model = ScheduleTranscription
        fields = ["key", "kind", "data"]
        read_only_fields = fields
        extra_kwargs = {
            "data": {
                "help_text": "Linked: The run's raw transcription JSON for this schedule; agent notes are inside it. Its shape varies by run."
            },
        }


class ScheduleReconciliationSerializer(serializers.ModelSerializer):
    corrected = serializers.SerializerMethodField(
        help_text="Derived: True when outcome is mixed, so the saved result matches no single transcription."
    )
    edited_fields = serializers.SerializerMethodField(
        help_text="Derived: Fields the reviewer typed by hand rather than taking from a transcription."
    )

    class Meta:
        model = ScheduleReconciliation
        fields = ["outcome", "corrected", "applied_at", "edited_fields"]
        read_only_fields = fields
        extra_kwargs = {
            "outcome": {
                "help_text": "Linked: How the reviewer resolved the transcriptions: retained_current, promoted_candidate, mixed, or rolled_back."
            },
            "applied_at": {
                "help_text": "Linked: When the reviewer saved the reconciliation."
            },
        }

    @extend_schema_field(serializers.BooleanField())
    def get_corrected(self, obj):
        # Mixed means the saved result matches no single source as a whole.
        return obj.outcome == ScheduleReconciliation.Outcome.MIXED

    @extend_schema_field(serializers.ListField(child=serializers.CharField()))
    def get_edited_fields(self, obj):
        return [
            override["field"]
            for override in (obj.decisions or {}).get("reviewer_overrides", [])
        ]


class ReligiousBodySerializer(serializers.ModelSerializer):
    transcriptions = serializers.SerializerMethodField(
        help_text="Linked: Immutable candidate transcriptions of the schedule, one per run, oldest first. The saved result is the record's own fields, never an entry here."
    )
    reconciliation = serializers.SerializerMethodField(
        help_text="Linked: The latest reviewer reconciliation of the transcriptions, or null if none."
    )
    location_details = serializers.SerializerMethodField(
        help_text="Linked: Where the congregation is: matched populated place, county, and state, plus the transcribed address and urban/rural code."
    )
    denomination_details = DenominationSerializer(
        source="denomination",
        read_only=True,
        allow_null=True,
        help_text="Linked: The congregation's denomination, or null if none is assigned.",
    )
    membership_details = serializers.SerializerMethodField(
        help_text="Transcribed: Membership and religious-school counts (form questions 1-6, 16-24), or null if the schedule has no membership section."
    )
    pastors = serializers.SerializerMethodField(
        help_text="Transcribed: Clergy listed on the schedule, principal pastor first, then assistants; null if none."
    )
    finances = serializers.SerializerMethodField(
        help_text="Transcribed: Property values, debts, and expenditures (form questions 8-15). Always an object; its values may be null."
    )
    urls = serializers.SerializerMethodField(
        help_text="Derived: Links to the schedule page, its image, and the data browser."
    )
    schedule_id = serializers.SerializerMethodField(
        help_text="Transcribed: Schedule number as written on the form. A string, and not unique: many schedules share a number. Letter suffixes such as 7a are the Census Bureau's own numbering."
    )
    record_id = serializers.IntegerField(
        source="census_record.resource_id",
        read_only=True,
        allow_null=True,
        help_text="Identifier: Unique ID of the census schedule record; the number in urls.self.",
    )
    has_location = serializers.SerializerMethodField(
        help_text="Derived: True when the schedule is linked to a populated place, which supplies lat, lon, and city_name. Most records without one still have county and state."
    )

    num_assistant_pastors = serializers.SerializerMethodField(
        help_text="Transcribed: Number of assistant pastors (form question 26)." + BLANK
    )
    respondent = serializers.SerializerMethodField(
        help_text="Transcribed: The person who signed the schedule, or null if nothing was transcribed."
    )
    processing = serializers.SerializerMethodField(
        help_text="Transcribed: Census Bureau intake stamps, or null if none were transcribed."
    )
    marginalia = serializers.SerializerMethodField(
        help_text="Transcribed: Handwritten marks on the schedule not captured in other fields, or null if none."
    )

    class Meta:
        model = ReligiousBody
        fields = [
            "id",
            "name",
            "census_code",
            "division",
            "schedule_id",
            "record_id",
            "transcriptions",
            "reconciliation",
            "has_location",
            "location_details",
            "denomination_details",
            "membership_details",
            "num_edifices",
            "has_pastors_residence",
            "finances",
            "pastors",
            "num_assistant_pastors",
            "respondent",
            "processing",
            "marginalia",
            "urls",
        ]
        read_only_fields = fields
        extra_kwargs = {
            "id": {
                "help_text": "Identifier: Stable key for the congregation; use it with religious-bodies/{id}/."
            },
            "name": {
                "help_text": "Transcribed: Local church name as written on the schedule (form question c)."
            },
            "census_code": {
                "help_text": "Transcribed: Census code written in the schedule header."
            },
            "division": {
                "help_text": "Transcribed: Division or conference (form question b)."
            },
            "num_edifices": {
                "help_text": "Transcribed: Number of church edifices (form question 7)."
                + BLANK
            },
            "has_pastors_residence": {
                "help_text": "Transcribed: Whether the church owns a pastor's residence (form question 10). Null when blank or illegible."
            },
        }

    def _decimal_to_float(self, value):
        """Convert a Decimal field value to a float, or None if null."""
        if value is not None:
            return float(value)
        return None

    @extend_schema_field(serializers.BooleanField())
    def get_has_location(self, obj):
        return (
            obj.census_record is not None
            and obj.census_record.populated_place is not None
        )

    @extend_schema_field(ScheduleTranscriptionSerializer(many=True))
    def get_transcriptions(self, obj):
        transcriptions = getattr(obj.census_record, "_api_transcriptions", [])
        return ScheduleTranscriptionSerializer(transcriptions, many=True).data

    @extend_schema_field(ScheduleReconciliationSerializer(allow_null=True))
    def get_reconciliation(self, obj):
        # Prefetched newest first; only the latest event describes the saved data.
        reconciliations = getattr(obj.census_record, "_api_reconciliations", [])
        if not reconciliations:
            return None
        return ScheduleReconciliationSerializer(reconciliations[0]).data

    @extend_schema_field(serializers.CharField(allow_null=True))
    def get_schedule_id(self, obj):
        if obj.census_record:
            return obj.census_record.schedule_id
        return None

    @extend_schema_field(LocationDetailsSerializer(allow_null=True))
    def get_location_details(self, obj):
        if obj.census_record:
            pp = obj.census_record.populated_place
            county = obj.census_record.county
            return {
                "lat": pp.lat if pp else None,
                "lon": pp.lon if pp else None,
                "city_name": pp.name if pp else None,
                "map_name": pp.name if pp else None,
                "place_id": pp.place_id if pp else None,
                "county_ahcb": county.ahcb_id if county else None,
                "county_name": county.name if county else None,
                "state_name": county.state.code if county and county.state else None,
                "address": obj.address,
                "urban_rural_code": obj.urban_rural_code,
            }
        return None

    @extend_schema_field(MembershipSerializer(allow_null=True))
    def get_membership_details(self, obj):
        memberships = getattr(obj, "_api_memberships", [])
        if not memberships:
            return None
        return MembershipSerializer(memberships[0]).data

    @extend_schema_field(FinancesSerializer())
    def get_finances(self, obj):
        return {
            "expenditures": self._decimal_to_float(obj.expenses),
            "benevolences": self._decimal_to_float(obj.benevolences),
            "total_expenditures": self._decimal_to_float(obj.total_expenditures),
            "edifice_value": self._decimal_to_float(obj.edifice_value),
            "edifice_debt": self._decimal_to_float(obj.edifice_debt),
            "residence_value": self._decimal_to_float(obj.residence_value),
            "residence_debt": self._decimal_to_float(obj.residence_debt),
        }

    @extend_schema_field(UrlsSerializer())
    def get_urls(self, obj):
        request = self.context.get("request")
        base_url = request.build_absolute_uri("/") if request else ""
        base_url = base_url.rstrip("/")

        # URL to the individual schedule detail page
        schedule_url = None
        if obj.census_record:
            schedule_url = f"{base_url}/census/record/{obj.census_record.resource_id}/"

        # URL to the data table filtered by census family
        family_census_url = None
        if obj.denomination and obj.denomination.family_census:
            family_census_url = (
                f"{base_url}/census/browser/?family={obj.denomination.family_census}"
            )

        # URL to the data table filtered by relec family and denomination
        family_relec_url = None
        if obj.denomination and obj.denomination.family_relec:
            family_relec_url = (
                f"{base_url}/census/browser/"
                f"?family={obj.denomination.family_relec}"
                f"&denomination={obj.denomination.id}"
            )

        # Image URL from object storage
        image_url = None
        if obj.census_record and obj.census_record.original_image:
            image_url = obj.census_record.original_image.url

        return {
            "self": schedule_url,
            "image": image_url,
            "family_census": family_census_url,
            "family_relec": family_relec_url,
        }

    @extend_schema_field(ClergySerializer(many=True, allow_null=True))
    def get_pastors(self, obj):
        clergy = getattr(obj.census_record, "_api_clergy", [])
        if not clergy:
            return None
        return ClergySerializer(clergy, many=True).data

    @extend_schema_field(serializers.IntegerField(allow_null=True))
    def get_num_assistant_pastors(self, obj):
        if obj.census_record:
            return obj.census_record.num_assistant_pastors
        return None

    @extend_schema_field(RespondentSerializer(allow_null=True))
    def get_respondent(self, obj):
        if not obj.census_record:
            return None
        cs = obj.census_record
        if not any(
            [
                cs.respondent_name,
                cs.respondent_title,
                cs.respondent_po_address,
                cs.respondent_date_signed,
            ]
        ):
            return None
        return {
            "name": cs.respondent_name or None,
            "title": cs.respondent_title or None,
            "po_address": cs.respondent_po_address or None,
            "date_signed": cs.respondent_date_signed or None,
        }

    @extend_schema_field(ProcessingSerializer(allow_null=True))
    def get_processing(self, obj):
        if not obj.census_record:
            return None
        cs = obj.census_record
        if not any([cs.date_received, cs.district_stamp, cs.denomination_code_stamp]):
            return None
        return {
            "date_received": cs.date_received.isoformat() if cs.date_received else None,
            "district_stamp": cs.district_stamp or None,
            "denomination_code_stamp": cs.denomination_code_stamp or None,
        }

    @extend_schema_field(MarginaliaSerializer(many=True, allow_null=True))
    def get_marginalia(self, obj):
        if obj.census_record:
            return obj.census_record.marginalia or None
        return None


class ReligiousBodyMapSerializer(ReligiousBodySerializer):
    """Reduced religious-body representation for high-volume map requests."""

    class Meta(ReligiousBodySerializer.Meta):
        fields = [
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
        ]


class ReligiousBodyPointsSerializer(ReligiousBodySerializer):
    """Smallest representation: enough to plot and label a congregation."""

    total_members = serializers.SerializerMethodField(
        help_text="Transcribed: Total members by sex (form question 3); the same value as membership_details.total_members in the full view."
        + BLANK
    )

    class Meta(ReligiousBodySerializer.Meta):
        fields = [
            "id",
            "name",
            "record_id",
            "has_location",
            "location_details",
            "denomination_details",
            "total_members",
        ]

    @extend_schema_field(serializers.IntegerField(allow_null=True))
    def get_total_members(self, obj):
        memberships = getattr(obj, "_api_memberships", [])
        return memberships[0].total_members_by_sex if memberships else None
