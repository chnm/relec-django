# census/api_views.py
import hashlib

from django.core.cache import cache
from django.core.paginator import Paginator
from django.db.models import Count, Prefetch
from django.utils.cache import patch_cache_control
from django.utils.decorators import method_decorator
from django.views.decorators.cache import cache_page
from django_filters.rest_framework import DjangoFilterBackend
from drf_spectacular.utils import (
    OpenApiParameter,
    OpenApiResponse,
    PolymorphicProxySerializer,
    extend_schema,
    extend_schema_view,
)
from rest_framework import filters, viewsets
from rest_framework.decorators import action
from rest_framework.exceptions import ValidationError
from rest_framework.pagination import PageNumberPagination
from rest_framework.response import Response

# Cache TTL: 1 hour (data changes infrequently)
API_CACHE_TTL = 60 * 60

from .filters import ReligiousBodyFilter
from .models import (
    CensusSchedule,
    Clergy,
    Denomination,
    Membership,
    ReligiousBody,
    ScheduleReconciliation,
    ScheduleTranscription,
)
from .serializers import (
    DenominationFamiliesSerializer,
    DenominationSerializer,
    FamilyStatsListSerializer,
    ReligiousBodyMapSerializer,
    ReligiousBodyPointsSerializer,
    ReligiousBodySerializer,
)


class RejectUnknownParamsMixin:
    """400 on unknown list params, so a misspelled filter can't return everything."""

    # "format" is DRF's renderer override; "_" is the site maps' cache-buster.
    allowed_params = frozenset({"page", "page_size", "search", "format", "_"})

    def list(self, request, *args, **kwargs):
        unknown = sorted(set(request.query_params) - self.allowed_params)
        if unknown:
            raise ValidationError(
                {name: ["Unknown query parameter."] for name in unknown}
            )
        return super().list(request, *args, **kwargs)


UNKNOWN_PARAMS_RESPONSE = OpenApiResponse(
    response={
        "type": "object",
        "additionalProperties": {"type": "array", "items": {"type": "string"}},
    },
    description=(
        "A query parameter is unknown (likely misspelled) or invalid. Keys are "
        'the offending parameter names, e.g. {"famly_relec": ["Unknown query parameter."]}.'
    ),
)


class CappedPageNumberPagination(PageNumberPagination):
    page_size_query_param = "page_size"

    def get_schema_operation_parameters(self, view):
        parameters = super().get_schema_operation_parameters(view)
        for parameter in parameters:
            if parameter["name"] == self.page_size_query_param:
                parameter["schema"]["maximum"] = self.max_page_size
                parameter["description"] = (
                    f"Results per page (default {self.page_size}, "
                    f"maximum {self.max_page_size})."
                )
        return parameters


class DenominationPagination(CappedPageNumberPagination):
    max_page_size = 1000


@extend_schema_view(
    list=extend_schema(
        responses={200: DenominationSerializer(many=True), 400: UNKNOWN_PARAMS_RESPONSE}
    )
)
@method_decorator(cache_page(API_CACHE_TTL), name="dispatch")
class DenominationViewSet(RejectUnknownParamsMixin, viewsets.ReadOnlyModelViewSet):
    queryset = Denomination.objects.all().order_by("name")
    serializer_class = DenominationSerializer
    pagination_class = DenominationPagination
    allowed_params = RejectUnknownParamsMixin.allowed_params | {
        "family_census",
        "family_relec",
    }
    filter_backends = [DjangoFilterBackend, filters.SearchFilter]
    filterset_fields = ["family_census", "family_relec"]
    search_fields = ["name"]

    @extend_schema(filters=False, responses=DenominationFamiliesSerializer)
    @action(detail=False, methods=["get"], pagination_class=None)
    def families(self, request):
        """Return unique denomination families for filtering - only those with location data"""
        location_filter = {
            "religiousbody__census_record__populated_place__isnull": False,
        }

        # Single query per family type using aggregation instead of N+1 loop
        census_family_data = (
            Denomination.objects.filter(**location_filter)
            .exclude(family_census__isnull=True)
            .exclude(family_census="")
            .values("family_census")
            .annotate(count=Count("id", distinct=True))
            .order_by("family_census")
        )

        relec_family_data = (
            Denomination.objects.filter(**location_filter)
            .exclude(family_relec__isnull=True)
            .exclude(family_relec="")
            .values("family_relec")
            .annotate(count=Count("id", distinct=True))
            .order_by("family_relec")
        )

        return Response(
            {
                "census_families": [
                    {"name": f["family_census"], "count": f["count"]}
                    for f in census_family_data
                ],
                "relec_families": [
                    {"name": f["family_relec"], "count": f["count"]}
                    for f in relec_family_data
                ],
            }
        )

    @extend_schema(
        filters=False,
        parameters=[
            OpenApiParameter(
                "family_relec",
                str,
                description="RelEc family; omit for every family. Unpaginated.",
            )
        ],
        responses=DenominationSerializer(many=True),
    )
    @action(detail=False, methods=["get"], pagination_class=None)
    def by_family(self, request):
        """Return denominations filtered by RelEc family and with location data."""
        family = request.query_params.get("family_relec", None)

        # Base filter for location data - use new location hierarchy through census_record
        location_filter = {
            "religiousbody__census_record__populated_place__isnull": False,
        }

        if family:
            denominations = (
                Denomination.objects.filter(family_relec=family, **location_filter)
                .distinct()
                .order_by("name")
            )
        else:
            denominations = (
                Denomination.objects.filter(**location_filter)
                .distinct()
                .order_by("family_relec", "name")
            )

        serializer = self.get_serializer(denominations, many=True)
        return Response(serializer.data)


class ReligiousBodyPagination(CappedPageNumberPagination):
    """Custom pagination that includes matched denominations in the response."""

    max_page_size = 5000
    # Parameters that pick a page or a representation, not the matching records.
    totals_ignored_params = frozenset(
        {"page", "page_size", "format", "_", "view", "ordering"}
    )

    def get_page_size(self, request):
        page_size = super().get_page_size(request)
        # HTML previews expand large payloads; JSON map batches stay unchanged.
        if request.accepted_renderer.format == "api":
            return min(page_size, self.page_size)
        return page_size

    def paginate_queryset(self, queryset, request, view=None):
        # The count and the denomination names scan every matching record and
        # are the same on every page of one filter, so compute them once per
        # filter rather than once per page.
        key = self._totals_cache_key(request)
        totals = cache.get(key)
        if totals is None:
            totals = (
                queryset.count(),
                list(
                    queryset.filter(denomination__isnull=False)
                    .values_list("denomination__name", flat=True)
                    .distinct()
                    .order_by("denomination__name")
                ),
            )
            cache.set(key, totals, API_CACHE_TTL)
        self._total_count, self.matched_denominations = totals
        return super().paginate_queryset(queryset, request, view)

    def _totals_cache_key(self, request):
        filters = sorted(
            (name, value)
            for name, values in request.query_params.lists()
            if name not in self.totals_ignored_params
            for value in values
        )
        digest = hashlib.sha256(repr(filters).encode()).hexdigest()
        return f"religious-bodies-totals:{digest}"

    def django_paginator_class(self, queryset, page_size):
        paginator = Paginator(queryset, page_size)
        # Shadows Paginator's cached_property, so it never runs its own COUNT.
        paginator.count = self._total_count
        return paginator

    def get_paginated_response(self, data):
        from collections import OrderedDict

        return Response(
            OrderedDict(
                [
                    ("count", self.page.paginator.count),
                    ("denominations", self.matched_denominations),
                    ("next", self.get_next_link()),
                    ("previous", self.get_previous_link()),
                    ("results", data),
                ]
            )
        )

    def get_paginated_response_schema(self, schema):
        schema = super().get_paginated_response_schema(schema)
        schema["required"] = ["count", "denominations", "results"]
        schema["properties"]["denominations"] = {
            "type": "array",
            "items": {"type": "string"},
            "description": "Distinct denomination names across every page of the filtered results, sorted.",
        }
        return schema


VIEW_PARAMETER = OpenApiParameter(
    "view",
    enum=["map", "points"],
    description=(
        "Omit for full records. 'map' drops transcriptions, reconciliation, "
        "pastors, num_assistant_pastors, respondent, processing, and "
        "marginalia. 'points' returns only id, name, record_id, "
        "has_location, location_details, denomination_details, and "
        "total_members."
    ),
)


def religious_body_views_any_of(result, generator, request, public):
    """Schema postprocessing hook: the views nest (points within map within
    full), so a full record matches all three and oneOf would reject it."""
    component = result["components"]["schemas"]["ReligiousBodyAnyView"]
    component["anyOf"] = component.pop("oneOf")
    return result


def religious_body_any_view(many):
    return PolymorphicProxySerializer(
        component_name="ReligiousBodyAnyView",
        serializers=[
            ReligiousBodySerializer,
            ReligiousBodyMapSerializer,
            ReligiousBodyPointsSerializer,
        ],
        resource_type_field_name=None,
        many=many,
    )


@extend_schema_view(
    list=extend_schema(
        parameters=[
            VIEW_PARAMETER,
            OpenApiParameter(
                "transcription_status",
                enum=[code for code, _ in CensusSchedule.TRANSCRIPTION_STATUS_CHOICES],
                description=ReligiousBodyFilter.base_filters[
                    "transcription_status"
                ].extra["help_text"],
            ),
            OpenApiParameter(
                "ordering",
                enum=[
                    field
                    for name in ("census_record__schedule_id", "name", "id")
                    for field in (name, f"-{name}")
                ],
                description=(
                    "Sort order; prefix '-' for descending. Default "
                    "census_record__schedule_id, a string, so it sorts lexically "
                    "('10' before '2'). Ties break on id."
                ),
            ),
        ],
        responses={
            200: religious_body_any_view(many=True),
            400: UNKNOWN_PARAMS_RESPONSE,
        },
    ),
    retrieve=extend_schema(
        parameters=[VIEW_PARAMETER], responses=religious_body_any_view(many=False)
    ),
)
@method_decorator(cache_page(API_CACHE_TTL), name="dispatch")
class ReligiousBodyViewSet(RejectUnknownParamsMixin, viewsets.ReadOnlyModelViewSet):
    """
    Consolidated congregation-level endpoint.

    Returns all congregation data including location, denomination, membership,
    finances, pastors, candidate transcriptions, and schedule IDs.

    Query Parameters:
        - denomination: Filter by denomination ID (integer)
        - family_census: Filter by census family name
        - family_relec: Filter by RelEc family name
        - transcription_status: Filter by transcription status (e.g., 'approved')
        - exclude_families: Comma-separated census families to exclude
        - urban_rural: Filter by 'urban' or 'rural'
        - bounds: Geographic bounding box as 'south,west,north,east'
        - has_location: Filter by the presence of a populated place
        - corrected: Filter by whether the latest reconciliation saved a
          person's correction rather than one source as-is
        - search: Search by name, address, or census code
        - page: Page number (default page size 100)
        - page_size: Number of records per page (maximum 5000 JSON, 100 HTML)
        - ordering: Order by name, id, or census_record__schedule_id
          (a string, so it sorts lexically)
        - view: Use "map" for a reduced high-volume response, or "points"
          for only id, name, location, denomination, and total_members
    """

    queryset = (
        ReligiousBody.objects.all()
        .select_related(
            "denomination",
            "census_record",
            "census_record__county__state",
            "census_record__populated_place",
        )
        .defer(
            "census_record__ai_transcription",
            "census_record__human_transcription",
        )
        .order_by("census_record__schedule_id")
    )
    serializer_class = ReligiousBodySerializer
    pagination_class = ReligiousBodyPagination
    filter_backends = [
        DjangoFilterBackend,
        filters.SearchFilter,
        filters.OrderingFilter,
    ]
    filterset_class = ReligiousBodyFilter
    search_fields = ["name", "address", "census_code"]
    ordering_fields = ["census_record__schedule_id", "name", "id"]
    ordering = ["census_record__schedule_id"]
    reduced_views = {
        "map": ReligiousBodyMapSerializer,
        "points": ReligiousBodyPointsSerializer,
    }
    allowed_params = (
        RejectUnknownParamsMixin.allowed_params
        | {"ordering", "view"}
        | set(ReligiousBodyFilter.base_filters)
    )

    def filter_queryset(self, queryset):
        queryset = super().filter_queryset(queryset)
        # schedule_id and name repeat; without a unique tiebreaker, pages can
        # repeat or skip records.
        return queryset.order_by(*queryset.query.order_by, "pk")

    def get_queryset(self):
        queryset = (
            super()
            .get_queryset()
            .prefetch_related(
                Prefetch(
                    "membership",
                    queryset=Membership.objects.order_by("pk"),
                    to_attr="_api_memberships",
                )
            )
        )
        if self.request.query_params.get("view") not in self.reduced_views:
            queryset = queryset.prefetch_related(
                Prefetch(
                    "census_record__clergy",
                    queryset=Clergy.objects.order_by("is_assistant", "pk"),
                    to_attr="_api_clergy",
                ),
                Prefetch(
                    "census_record__transcriptions",
                    queryset=ScheduleTranscription.objects.select_related(
                        "run"
                    ).order_by("created_at", "pk"),
                    to_attr="_api_transcriptions",
                ),
                Prefetch(
                    "census_record__reconciliations",
                    queryset=ScheduleReconciliation.objects.only(
                        "census_schedule", "outcome", "applied_at", "decisions"
                    ).order_by("-applied_at", "-pk"),
                    to_attr="_api_reconciliations",
                ),
            )
        return queryset

    def get_serializer_class(self):
        return self.reduced_views.get(
            self.request.query_params.get("view"), super().get_serializer_class()
        )

    def finalize_response(self, request, response, *args, **kwargs):
        response = super().finalize_response(request, response, *args, **kwargs)
        # cache_page stores into the per-worker LocMemCache, so a 5000-record
        # page (~19 MB) would sit in every worker that served one for an hour.
        # Private keeps it out of the page cache and of shared caches.
        if self._requests_bulk_page(request):
            patch_cache_control(response, private=True)
        return response

    def _requests_bulk_page(self, request):
        try:
            requested = int(request.query_params.get("page_size", ""))
        except ValueError:
            return False
        return requested > self.paginator.page_size

    @extend_schema(filters=False, responses=FamilyStatsListSerializer)
    @action(detail=False, methods=["get"], pagination_class=None)
    def denomination_families(self, request):
        """
        List unique denomination families with counts.

        Returns both census families and RelEc families, with counts of denominations
        and congregations in each family. Uses aggregation to avoid N+1 queries.
        """
        from django.db.models import Q

        # Census families — single query with all counts
        census_families_data = (
            Denomination.objects.filter(family_census__isnull=False)
            .exclude(family_census="")
            .values("family_census")
            .annotate(
                denomination_count=Count("id", distinct=True),
                total_congregation_count=Count("religiousbody", distinct=True),
                congregation_count_with_location=Count(
                    "religiousbody",
                    distinct=True,
                    filter=Q(
                        religiousbody__census_record__populated_place__isnull=False
                    ),
                ),
            )
            .order_by("family_census")
        )

        # RelEc families — single query with all counts
        relec_families_data = (
            Denomination.objects.filter(family_relec__isnull=False)
            .exclude(family_relec="")
            .values("family_relec")
            .annotate(
                denomination_count=Count("id", distinct=True),
                total_congregation_count=Count("religiousbody", distinct=True),
                congregation_count_with_location=Count(
                    "religiousbody",
                    distinct=True,
                    filter=Q(
                        religiousbody__census_record__populated_place__isnull=False
                    ),
                ),
            )
            .order_by("family_relec")
        )

        return Response(
            {
                "census_families": [
                    {
                        "name": f["family_census"],
                        "denominations": f["denomination_count"],
                        "congregations": f["congregation_count_with_location"],
                        "total_congregations": f["total_congregation_count"],
                        "has_location_data": f["congregation_count_with_location"] > 0,
                    }
                    for f in census_families_data
                ],
                "relec_families": [
                    {
                        "name": f["family_relec"],
                        "denominations": f["denomination_count"],
                        "congregations": f["congregation_count_with_location"],
                        "total_congregations": f["total_congregation_count"],
                        "has_location_data": f["congregation_count_with_location"] > 0,
                    }
                    for f in relec_families_data
                ],
            }
        )
