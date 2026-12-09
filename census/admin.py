import csv
import datetime
import json
import os
import re
from collections import defaultdict

import requests
from django import forms
from django.conf import settings
from django.contrib import admin, messages
from django.contrib.admin import helpers
from django.contrib.auth.admin import UserAdmin as BaseUserAdmin
from django.contrib.auth.models import User
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import IntegrityError, models, transaction
from django.http import HttpResponse, HttpResponseRedirect, JsonResponse
from django.shortcuts import get_object_or_404, render
from django.urls import path, reverse
from django.utils import timezone
from django.utils.html import format_html
from import_export.admin import ImportExportModelAdmin
from requests.adapters import HTTPAdapter
from requests.exceptions import RequestException
from simple_history.utils import bulk_update_with_history
from unfold.admin import ModelAdmin, StackedInline
from unfold.contrib.import_export.forms import ExportForm, ImportForm
from urllib3.util.retry import Retry

from location.models import PopulatedPlace

from .models import (
    CensusSchedule,
    Clergy,
    Denomination,
    DenominationCensusReport,
    Membership,
    ReconciliationSource,
    ReligiousBody,
    RunPublication,
    RunPublicationItem,
    ScheduleReconciliation,
    ScheduleTranscription,
    TranscriptionBatch,
    TranscriptionJob,
    TranscriptionModel,
    TranscriptionRun,
)
from .resources import CensusScheduleResource, DenominationResource
from .transcription.comparison import source_raw_json
from .transcription.contracts import CONTRACT_VERSION
from .transcription.publishing import (
    cancel_publication,
    confirm_publication,
    start_publication,
)
from .transcription.reconciliation import (
    ReconciliationError,
    apply_reconciliation,
    build_reconciliation_preview,
    canonical_fingerprint,
    latest_reversible_reconciliation,
    rollback_reconciliation,
    serialize_canonical,
)
from .transcription.schedule_form import schedule_form_layout
from .transcription.services import (
    BatchRecoveryError,
    LaunchError,
    attach_provider_batch,
    fail_recovery_batch,
    launch_transcription_run,
    transcription_selection_summary,
    worker_status,
)
from .transcription.status import AI_STATUS_LABELS, with_ai_status
from .transcription.usage import (
    USAGE_EXPORT_FIELDS,
    configured_pricing_snapshots,
    historical_cost_estimates,
    usage_export_rows,
    usage_report,
)
from .workflow import (
    LOCKED_FOR_TRANSCRIBERS,
    TRANSCRIBER_ACTIONS,
    is_reviewer,
    is_transcriber_only,
    schedules_with_religious_bodies,
)


class HasLocationFilter(admin.SimpleListFilter):
    """Custom filter to show records with/without locations"""

    title = "Has Location"
    parameter_name = "has_location"

    def lookups(self, request, model_admin):
        return (
            ("yes", "Has Location"),
            ("no", "Missing Location"),
        )

    def queryset(self, request, queryset):
        if self.value() == "yes":
            return queryset.filter(census_record__populated_place__isnull=False)
        if self.value() == "no":
            return queryset.filter(census_record__populated_place__isnull=True)
        return queryset


class HasCountyFilter(admin.SimpleListFilter):
    """Custom filter to show records with/without county information"""

    title = "Has County"
    parameter_name = "has_county"

    def lookups(self, request, model_admin):
        return (
            ("yes", "Has County"),
            ("no", "Missing County"),
        )

    def queryset(self, request, queryset):
        if self.value() == "yes":
            return queryset.filter(census_record__county__isnull=False)
        if self.value() == "no":
            return queryset.filter(census_record__county__isnull=True)
        return queryset


class CensusScheduleDenominationFilter(admin.RelatedFieldListFilter):
    """Include the census denomination ID in schedule filter labels."""

    def field_choices(self, field, request, model_admin):
        choices = list(super().field_choices(field, request, model_admin))
        denomination_ids = {
            denomination.pk: denomination.denomination_id
            for denomination in Denomination.objects.filter(
                pk__in=[pk for pk, _label in choices]
            )
        }

        return [
            (
                pk,
                f"{label} ({denomination_ids[pk]})"
                if denomination_ids.get(pk)
                else label,
            )
            for pk, label in choices
        ]


class CensusScheduleLocationFilter(admin.SimpleListFilter):
    """Custom filter for Census Schedules based on their Religious Body locations"""

    title = "Census Schedule Location Status"
    parameter_name = "schedule_location_status"

    def lookups(self, request, model_admin):
        return (
            ("has_county", "Has County"),
            ("missing_county", "Missing County"),
            ("missing_location", "Missing Location"),
        )

    def queryset(self, request, queryset):
        if self.value() == "has_county":
            return queryset.filter(county__isnull=False)
        if self.value() == "missing_county":
            return queryset.filter(county__isnull=True)
        if self.value() == "missing_location":
            return queryset.filter(county__isnull=True, populated_place__isnull=True)
        return queryset


class AITranscriptionFilter(admin.SimpleListFilter):
    """Filter schedules by their latest AI workflow state."""

    title = "AI status"
    parameter_name = "ai_status"

    def lookups(self, request, model_admin):
        return tuple(AI_STATUS_LABELS.items())

    def queryset(self, request, queryset):
        if self.value() in AI_STATUS_LABELS:
            return with_ai_status(queryset).filter(_ai_status=self.value())
        return queryset


class TranscriptionRunFilter(admin.SimpleListFilter):
    """Schedules with output from one agent run, for selecting what to publish."""

    title = "Transcription run"
    parameter_name = "transcription_run"

    def lookups(self, request, model_admin):
        return [
            (run.pk, run.key)
            for run in TranscriptionRun.objects.filter(kind="agent").order_by(
                "-created_at", "-pk"
            )
        ]

    def queryset(self, request, queryset):
        if self.value():
            return queryset.filter(
                pk__in=ScheduleTranscription.objects.filter(
                    run_id=self.value()
                ).values("census_schedule_id")
            )
        return queryset


class TranscriptionWorkflowFilter(admin.SimpleListFilter):
    """Custom filter for common transcription workflow views"""

    title = "Transcription Workflow"
    parameter_name = "workflow_view"

    def lookups(self, request, model_admin):
        return (
            ("unassigned", "Unassigned Records"),
            ("assigned_to_me", "Assigned to Me"),
            ("review_queue", "Review Queue"),
            ("needs_review", "Needs Review"),
            ("in_progress", "In Progress"),
            ("completed", "Ready for Review"),
            ("approved", "Approved"),
        )

    def queryset(self, request, queryset):
        if self.value() == "unassigned":
            return queryset.filter(transcription_status="unassigned")
        elif self.value() == "assigned_to_me":
            return queryset.filter(
                models.Q(assigned_transcriber=request.user)
                | models.Q(assigned_reviewer=request.user)
            )
        elif self.value() == "review_queue":
            return queryset.filter(
                transcription_status__in=["needs_review", "completed"]
            )
        elif self.value() == "needs_review":
            return queryset.filter(transcription_status="needs_review")
        elif self.value() == "in_progress":
            return queryset.filter(transcription_status="in_progress")
        elif self.value() == "completed":
            return queryset.filter(transcription_status="completed")
        elif self.value() == "approved":
            return queryset.filter(transcription_status="approved")
        return queryset


class AssignmentStatusFilter(admin.SimpleListFilter):
    """Filter for assignment status"""

    title = "Assignment Status"
    parameter_name = "assignment_status"

    def lookups(self, request, model_admin):
        return (
            ("has_transcriber", "Has Transcriber"),
            ("no_transcriber", "No Transcriber"),
            ("has_reviewer", "Has Reviewer"),
            ("no_reviewer", "No Reviewer"),
            ("fully_assigned", "Fully Assigned (Both)"),
            ("unassigned", "Completely Unassigned"),
        )

    def queryset(self, request, queryset):
        if self.value() == "has_transcriber":
            return queryset.filter(assigned_transcriber__isnull=False)
        elif self.value() == "no_transcriber":
            return queryset.filter(assigned_transcriber__isnull=True)
        elif self.value() == "has_reviewer":
            return queryset.filter(assigned_reviewer__isnull=False)
        elif self.value() == "no_reviewer":
            return queryset.filter(assigned_reviewer__isnull=True)
        elif self.value() == "fully_assigned":
            return queryset.filter(
                assigned_transcriber__isnull=False, assigned_reviewer__isnull=False
            )
        elif self.value() == "unassigned":
            return queryset.filter(
                assigned_transcriber__isnull=True, assigned_reviewer__isnull=True
            )
        return queryset


def get_requests_session(retries=3, backoff_factor=0.3):
    """Configure a requests session with retries and backoff"""
    session = requests.Session()
    retry_strategy = Retry(
        total=retries,
        backoff_factor=backoff_factor,
        status_forcelist=[429, 500, 502, 503, 504],
    )
    adapter = HTTPAdapter(max_retries=retry_strategy)
    session.mount("http://", adapter)
    session.mount("https://", adapter)
    return session


# The following applies Unfold to the User model
admin.site.unregister(User)


@admin.register(User)
class UserAdmin(BaseUserAdmin, ModelAdmin):
    pass


class ClergyInline(StackedInline):
    model = Clergy
    extra = 0  # Changed from 1 to 0 to reduce initial queries
    tab = True
    show_change_link = (
        True  # Add link to edit in separate page instead of loading all data
    )

    def get_queryset(self, request):
        """Optimize queries for clergy inline"""
        qs = super().get_queryset(request)
        return qs.select_related("census_schedule")


class MembershipInline(StackedInline):
    model = Membership
    extra = 0  # Changed from 1 to 0 to reduce initial queries
    tab = True
    autocomplete_fields = ["religious_body"]
    show_change_link = (
        True  # Add link to edit in separate page instead of loading all data
    )

    def get_queryset(self, request):
        """Optimize queries for membership inline"""
        qs = super().get_queryset(request)
        return qs.select_related("census_record", "religious_body")


class ReligiousBodyInline(StackedInline):
    model = ReligiousBody
    autocomplete_fields = ["denomination"]
    extra = 0  # Changed from 1 to 0 to reduce initial queries
    tab = True
    show_change_link = (
        True  # Add link to edit in separate page instead of loading all data
    )

    # Only show fields relevant to the religious body itself
    # Location is now tracked at the CensusSchedule level
    fields = [
        "name",
        "denomination",
        "census_code",
        "division",
        "address",
        "urban_rural_code",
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

    def get_queryset(self, request):
        """Optimize queries for religious body inline"""
        qs = super().get_queryset(request)
        return qs.select_related("census_record", "denomination")

    def formfield_for_foreignkey(self, db_field, request, **kwargs):
        """Cache denomination queryset to avoid repeated database hits"""
        if db_field.name == "denomination":
            # Cache the queryset to prevent multiple loads
            if not hasattr(self, "_denomination_queryset"):
                self._denomination_queryset = Denomination.objects.all().order_by(
                    "name"
                )
            kwargs["queryset"] = self._denomination_queryset
        return super().formfield_for_foreignkey(db_field, request, **kwargs)


class ScheduleTranscriptionInline(StackedInline):
    model = ScheduleTranscription
    extra = 0
    tab = True
    fields = ["run", "data", "created_at"]
    readonly_fields = fields
    can_delete = False

    def has_add_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False

    def get_queryset(self, request):
        return super().get_queryset(request).select_related("run")


class ReviewerReadOnlyModelAdmin(ModelAdmin):
    """Expose orchestration evidence to reviewers without mutation rights."""

    def has_module_permission(self, request):
        return is_reviewer(request.user)

    def has_view_permission(self, request, obj=None):
        return is_reviewer(request.user)

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(RunPublication)
class RunPublicationAdmin(ReviewerReadOnlyModelAdmin):
    list_display = ["__str__", "state", "requested_by", "created_at", "finished_at"]
    list_filter = ["state"]

    def change_view(self, request, object_id, form_url="", extra_context=None):
        """Status page: progress, counts, and the confirm/cancel controls."""
        if not is_reviewer(request.user):
            raise PermissionDenied
        publication = get_object_or_404(
            RunPublication.objects.select_related("run"), pk=object_id
        )
        error = ""
        if request.method == "POST":
            if request.POST.get("cancel"):
                if cancel_publication(publication):
                    self.message_user(request, "Publication canceled.")
            elif request.POST.get("confirmed") != "yes":
                error = "Check the confirmation box before publishing."
            elif confirm_publication(
                publication, user=request.user, notes=request.POST.get("notes", "")
            ):
                self.message_user(request, "Publishing started.")
            if not error:
                return HttpResponseRedirect(request.path)

        State = RunPublication.State
        Item = RunPublicationItem
        items = publication.items
        total = items.count()
        case_counts = dict(
            items.exclude(case="").values_list("case").annotate(n=models.Count("pk"))
        )
        outcome_counts = dict(
            items.exclude(outcome="")
            .values_list("outcome")
            .annotate(n=models.Count("pk"))
        )
        previewed = sum(case_counts.values()) + items.filter(
            case="", outcome=Item.Outcome.FAILED
        ).count()
        return render(
            request,
            "admin/census/runpublication/status.html",
            {
                **self.admin_site.each_context(request),
                "opts": self.model._meta,
                "title": str(publication),
                "publication": publication,
                "total": total,
                "previewed": previewed,
                "processed": sum(outcome_counts.values()),
                "case_counts": [
                    (label, case_counts.get(value, 0))
                    for value, label in Item.Case.choices
                ],
                "outcome_counts": [
                    (label, outcome_counts.get(value, 0))
                    for value, label in Item.Outcome.choices
                ],
                "overwrite_warnings": items.filter(
                    case=Item.Case.PROMOTE, overwrite_warning=True
                ).count(),
                "problems": items.filter(
                    outcome__in=[Item.Outcome.FAILED, Item.Outcome.SKIPPED]
                )
                .exclude(case=Item.Case.NO_OUTPUT)
                .select_related("census_schedule")[:50],
                "working": publication.state in (State.PREVIEWING, State.PUBLISHING),
                "can_confirm": publication.state == State.READY,
                "can_cancel": publication.state
                in (State.PREVIEWING, State.READY, State.PUBLISHING),
                "error": error,
            },
        )


@admin.register(TranscriptionRun)
class TranscriptionRunAdmin(ReviewerReadOnlyModelAdmin):
    list_display = ["key", "kind", "job_progress", "token_summary", "created_at"]
    list_filter = ["kind"]
    search_fields = ["key"]
    readonly_fields = ["key", "kind", "metadata", "created_at", "token_usage"]

    def get_urls(self):
        urls = super().get_urls()
        custom_urls = [
            path(
                "usage/",
                self.admin_site.admin_view(self.usage_dashboard_view),
                name="census_transcription_usage",
            ),
            path(
                "usage/export.csv",
                self.admin_site.admin_view(self.usage_csv_view),
                name="census_transcription_usage_csv",
            ),
            path(
                "usage/export.json",
                self.admin_site.admin_view(self.usage_json_view),
                name="census_transcription_usage_json",
            ),
        ]
        return custom_urls + urls

    def _require_reporting_permission(self, request):
        if not self.has_view_permission(request):
            raise PermissionDenied

    def usage_dashboard_view(self, request):
        self._require_reporting_permission(request)
        context = {
            **self.admin_site.each_context(request),
            "title": "Claude usage & cost reporting",
            "opts": self.model._meta,
            "report": usage_report(),
        }
        return render(
            request,
            "admin/census/transcriptionrun/usage-dashboard.html",
            context,
        )

    def usage_csv_view(self, request):
        self._require_reporting_permission(request)
        response = HttpResponse(content_type="text/csv")
        response["Content-Disposition"] = (
            'attachment; filename="claude-transcription-usage.csv"'
        )
        writer = csv.DictWriter(response, fieldnames=USAGE_EXPORT_FIELDS)
        writer.writeheader()
        writer.writerows(usage_export_rows())
        return response

    def usage_json_view(self, request):
        self._require_reporting_permission(request)
        response = JsonResponse(
            list(usage_export_rows()),
            safe=False,
            json_dumps_params={"indent": 2},
        )
        response["Content-Disposition"] = (
            'attachment; filename="claude-transcription-usage.json"'
        )
        return response

    def get_queryset(self, request):
        return (
            super()
            .get_queryset(request)
            .annotate(
                job_count=models.Count("transcription_jobs"),
                queued_job_count=models.Count(
                    "transcription_jobs",
                    filter=models.Q(
                        transcription_jobs__state=TranscriptionJob.State.QUEUED
                    ),
                ),
                active_job_count=models.Count(
                    "transcription_jobs",
                    filter=models.Q(
                        transcription_jobs__state__in=(
                            TranscriptionJob.State.PREPARING,
                            TranscriptionJob.State.SUBMITTED,
                        )
                    ),
                ),
                succeeded_job_count=models.Count(
                    "transcription_jobs",
                    filter=models.Q(
                        transcription_jobs__state=TranscriptionJob.State.SUCCEEDED
                    ),
                ),
                attention_job_count=models.Count(
                    "transcription_jobs",
                    filter=models.Q(
                        transcription_jobs__state__in=(
                            TranscriptionJob.State.FAILED,
                            TranscriptionJob.State.EXPIRED,
                            TranscriptionJob.State.CANCELED,
                            TranscriptionJob.State.INVALID,
                            TranscriptionJob.State.NEEDS_RECOVERY,
                        )
                    ),
                ),
                aggregate_input_tokens=models.Sum("transcription_jobs__input_tokens"),
                aggregate_cache_creation_tokens=models.Sum(
                    "transcription_jobs__cache_creation_input_tokens"
                ),
                aggregate_cache_read_tokens=models.Sum(
                    "transcription_jobs__cache_read_input_tokens"
                ),
                aggregate_output_tokens=models.Sum("transcription_jobs__output_tokens"),
            )
        )

    @admin.display(description="Progress")
    def job_progress(self, obj):
        return (
            f"{obj.succeeded_job_count:,}/{obj.job_count:,} succeeded · "
            f"{obj.active_job_count:,} active · {obj.queued_job_count:,} queued · "
            f"{obj.attention_job_count:,} attention"
        )

    @admin.display(description="Tokens")
    def token_summary(self, obj):
        total_input = sum(
            value or 0
            for value in (
                obj.aggregate_input_tokens,
                obj.aggregate_cache_creation_tokens,
                obj.aggregate_cache_read_tokens,
            )
        )
        return f"in {total_input:,} / out {obj.aggregate_output_tokens or 0:,}"


@admin.register(ScheduleReconciliation)
class ScheduleReconciliationAdmin(ReviewerReadOnlyModelAdmin):
    list_display = [
        "census_schedule",
        "outcome",
        "reviewer",
        "applied_at",
    ]
    list_filter = ["outcome", "applied_at"]
    search_fields = [
        "census_schedule__schedule_id",
        "census_schedule__resource_id",
        "reviewer__username",
    ]
    readonly_fields = [
        "census_schedule",
        "reviewer",
        "outcome",
        "notes",
        "canonical_before",
        "canonical_after",
        "before_fingerprint",
        "after_fingerprint",
        "decisions",
        "reverses",
        "applied_at",
    ]


@admin.register(ReconciliationSource)
class ReconciliationSourceAdmin(ReviewerReadOnlyModelAdmin):
    list_display = ["transcription", "disposition", "reconciliation"]
    list_filter = ["disposition"]
    search_fields = [
        "transcription__run__key",
        "transcription__census_schedule__schedule_id",
    ]
    readonly_fields = ["reconciliation", "transcription", "disposition"]


@admin.register(TranscriptionBatch)
class TranscriptionBatchAdmin(ReviewerReadOnlyModelAdmin):
    list_display = [
        "id",
        "run",
        "state",
        "provider_batch_id",
        "request_count",
        "submitted_at",
        "collected_at",
    ]
    list_filter = ["state", "provider"]
    search_fields = ["provider_batch_id", "run__key"]
    readonly_fields = [field.name for field in TranscriptionBatch._meta.fields]
    actions = ["resolve_recovery_batch"]

    @admin.action(description="Resolve a batch that needs recovery", permissions=["view"])
    def resolve_recovery_batch(self, request, queryset):
        """Attach the console's batch ID, or mark the batch failed."""
        if not is_reviewer(request.user):
            self.message_user(
                request,
                "Only reviewers can resolve transcription batches.",
                level=messages.ERROR,
            )
            return None
        batches = list(queryset[:2])
        if len(batches) != 1:
            self.message_user(
                request, "Select exactly one batch to resolve.", level=messages.ERROR
            )
            return None
        batch = batches[0]
        if batch.state != TranscriptionBatch.State.NEEDS_RECOVERY:
            self.message_user(
                request, "That batch does not need recovery.", level=messages.ERROR
            )
            return None

        try:
            if request.POST.get("attach"):
                attach_provider_batch(
                    batch.pk, request.POST.get("provider_batch_id", ""), request.user
                )
                self.message_user(
                    request,
                    "Provider batch attached; the worker will collect its results.",
                    level=messages.SUCCESS,
                )
                return None
            if request.POST.get("fail"):
                count = fail_recovery_batch(batch.pk, request.user)
                self.message_user(
                    request,
                    f"Batch marked failed; {count} job{'s' if count != 1 else ''} "
                    "released; their schedules can be queued in a new run.",
                    level=messages.SUCCESS,
                )
                return None
        except BatchRecoveryError as exc:
            self.message_user(request, str(exc), level=messages.ERROR)

        return render(
            request,
            "admin/census/resolve-recovery-batch.html",
            {
                **self.admin_site.each_context(request),
                "opts": self.model._meta,
                "title": "Resolve a batch that needs recovery",
                "batch": batch,
                "job_count": batch.jobs.filter(
                    state=TranscriptionJob.State.NEEDS_RECOVERY
                ).count(),
                "provider_batch_id": request.POST.get("provider_batch_id", ""),
            },
        )


@admin.register(TranscriptionJob)
class TranscriptionJobAdmin(ReviewerReadOnlyModelAdmin):
    actions = ["cancel_queued_jobs"]
    list_display = [
        "custom_id",
        "census_schedule",
        "run",
        "state",
        "total_input_tokens_display",
        "output_tokens",
        "completed_at",
    ]
    list_filter = ["state", "run"]
    search_fields = [
        "custom_id",
        "census_schedule__schedule_id",
        "census_schedule__schedule_title",
        "run__key",
    ]
    readonly_fields = [field.name for field in TranscriptionJob._meta.fields]

    def get_queryset(self, request):
        return super().get_queryset(request).select_related("census_schedule", "run")

    @admin.display(description="Input tokens")
    def total_input_tokens_display(self, obj):
        return obj.total_input_tokens

    @admin.action(
        description="Cancel selected locally queued jobs", permissions=["view"]
    )
    def cancel_queued_jobs(self, request, queryset):
        """Cancel only jobs that have not been claimed or submitted."""
        if not is_reviewer(request.user):
            self.message_user(
                request,
                "Only reviewers can cancel queued Claude jobs.",
                level=messages.ERROR,
            )
            return
        selected_count = queryset.count()
        with transaction.atomic():
            queued_jobs = list(
                queryset.select_for_update(skip_locked=True).filter(
                    state=TranscriptionJob.State.QUEUED,
                    batch__isnull=True,
                    raw_result__isnull=True,
                )
            )
            completed_at = timezone.now()
            for job in queued_jobs:
                job.state = TranscriptionJob.State.CANCELED
                job.completed_at = completed_at
                job.error_type = "canceled_by_reviewer"
                job.error_message = (
                    f"Canceled by {request.user.get_username()} before claim."
                )
            if queued_jobs:
                bulk_update_with_history(
                    queued_jobs,
                    TranscriptionJob,
                    fields=[
                        "state",
                        "completed_at",
                        "error_type",
                        "error_message",
                    ],
                    batch_size=1000,
                    default_user=request.user,
                    default_change_reason="Canceled locally queued Claude job",
                )
        canceled_count = len(queued_jobs)
        skipped_count = selected_count - canceled_count
        self.message_user(
            request,
            f"Canceled {canceled_count:,} locally queued job(s); "
            f"skipped {skipped_count:,} claimed or completed job(s).",
            level=messages.SUCCESS if canceled_count else messages.WARNING,
        )


@admin.action(description="Fetch denominations from Apiary")
def sync_denominations(modeladmin, request, queryset):
    """Custom admin action to sync denominations from the API."""
    # Setup error logging
    timestamp = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
    log_dir = "logs"
    os.makedirs(log_dir, exist_ok=True)
    error_log = open(f"{log_dir}/sync_denominations_errors_{timestamp}.log", "w")

    skipped_count = 0
    success_count = 0

    try:
        # Fetch data from API
        session = get_requests_session()
        response = session.get(
            "https://data.chnm.org/relcensus/denominations", timeout=120
        )
        response.raise_for_status()
        denominations_data = response.json()

        for denom_data in denominations_data:
            # Check if any string field exceeds maximum length
            too_long = False
            for field, value in denom_data.items():
                if isinstance(value, str):
                    max_length = 50 if field == "denomination_id" else 255
                    if len(value) > max_length:
                        error_message = f"Skipping denomination with id={denom_data.get('denomination_id', 'unknown')}: {field} value exceeds {max_length} characters ({len(value)} chars)"
                        error_log.write(f"{datetime.datetime.now()}: {error_message}\n")
                        too_long = True
                        break

            if too_long:
                skipped_count += 1
                continue

            try:
                # Map the API response fields to our model fields
                Denomination.objects.update_or_create(
                    denomination_id=denom_data["denomination_id"],
                    defaults={
                        "name": denom_data["name"],
                        "short_name": denom_data["short_name"],
                        "family_relec": denom_data.get("family_relec", ""),
                        "family_census": denom_data.get("family_census", ""),
                    },
                )
                success_count += 1
            except Exception as e:
                error_message = f"Error saving denomination with id={denom_data.get('denomination_id', 'unknown')}: {str(e)}"
                error_log.write(f"{datetime.datetime.now()}: {error_message}\n")
                skipped_count += 1

        modeladmin.message_user(
            request,
            f"Synchronized {success_count} denominations, skipped {skipped_count} denominations with values exceeding maximum length",
            level=messages.SUCCESS,
        )
    except RequestException as e:
        modeladmin.message_user(
            request,
            f"Connection error: {str(e)}. Make sure the API is accessible at https://data.chnm.org/relcensus/denominations",
            level=messages.ERROR,
        )
    finally:
        error_log.close()


class DenominationCensusReportInline(StackedInline):
    model = DenominationCensusReport
    extra = 0
    readonly_fields = ["omeka_item_id", "omeka_media_id", "original_filename"]
    fields = [
        "title",
        "pdf_file",
        "original_filename",
        "omeka_item_id",
        "omeka_media_id",
    ]


@admin.register(Denomination)
class DenominationAdmin(ImportExportModelAdmin, ModelAdmin):
    import_form_class = ImportForm
    export_form_class = ExportForm
    resource_classes = [DenominationResource]
    list_display = [
        "name",
        "denomination_id",
        "family_relec",
        "family_census",
        "published_churches_count",
    ]
    search_fields = [
        "name",
        "short_name",
        "denomination_id",
        "family_relec",
        "family_census",
    ]
    ordering = ["name"]
    list_filter = ["family_relec", "family_census"]
    actions = [sync_denominations]
    inlines = [DenominationCensusReportInline]

    # Add history view
    history_list_display = ["changed_fields"]

    def get_search_results(self, request, queryset, search_term):
        """Optimize autocomplete search"""
        queryset, use_distinct = super().get_search_results(
            request, queryset, search_term
        )
        # Limit autocomplete results for performance
        if "autocomplete" in request.path:
            queryset = queryset[:50]
        return queryset, use_distinct


# Status change actions
def mark_unassigned(modeladmin, request, queryset):
    """Mark records as unassigned"""
    count = queryset.update(
        transcription_status="unassigned", assigned_transcriber=None
    )
    modeladmin.message_user(request, f"{count} records marked as unassigned.")


mark_unassigned.short_description = "Mark as unassigned"


def mark_assigned(modeladmin, request, queryset):
    """Mark records as assigned (keeps current transcriber)"""
    count = queryset.update(transcription_status="assigned")
    modeladmin.message_user(request, f"{count} records marked as assigned.")


mark_assigned.short_description = "Mark as assigned"


def mark_in_progress(modeladmin, request, queryset):
    """Mark records as in progress"""
    count = queryset.update(transcription_status="in_progress")
    modeladmin.message_user(request, f"{count} records marked as in progress.")


mark_in_progress.short_description = "Mark as in progress"


def mark_needs_review(modeladmin, request, queryset):
    """Mark records as needing review."""
    eligible = schedules_with_religious_bodies(queryset)
    count = eligible.update(transcription_status="needs_review")
    skipped = queryset.count() - count
    modeladmin.message_user(request, f"{count} records marked as needing review.")
    if skipped:
        modeladmin.message_user(
            request,
            f"{skipped} records skipped because they have no religious body.",
            level=messages.WARNING,
        )


mark_needs_review.short_description = "Mark imported records as needs review"


def mark_completed(modeladmin, request, queryset):
    """Submit completed student transcriptions for PI review."""
    eligible = schedules_with_religious_bodies(queryset)
    count = eligible.update(transcription_status="completed")
    skipped = queryset.count() - count
    modeladmin.message_user(request, f"{count} records marked as ready for review.")
    if skipped:
        modeladmin.message_user(
            request,
            f"{skipped} records skipped because they have no religious body.",
            level=messages.WARNING,
        )


mark_completed.short_description = "Mark as ready for review"


# Assignment actions
def assign_to_me(modeladmin, request, queryset):
    """Admin action to assign records to current user"""
    if is_transcriber_only(request.user):
        count = queryset.update(
            assigned_transcriber=request.user, transcription_status="assigned"
        )
        modeladmin.message_user(
            request, f"{count} records assigned to you for transcription."
        )
    elif is_reviewer(request.user):
        count = queryset.update(assigned_reviewer=request.user)
        modeladmin.message_user(request, f"{count} records assigned to you for review.")
    else:
        modeladmin.message_user(
            request, "You don't have permission to assign records.", level="ERROR"
        )


assign_to_me.short_description = "Assign selected items to me"


def unassign_transcriber(modeladmin, request, queryset):
    """Remove transcriber assignment"""
    count = queryset.update(assigned_transcriber=None)
    modeladmin.message_user(request, f"Transcriber removed from {count} records.")


unassign_transcriber.short_description = "Remove transcriber assignment"


def unassign_reviewer(modeladmin, request, queryset):
    """Remove reviewer assignment"""
    count = queryset.update(assigned_reviewer=None)
    modeladmin.message_user(request, f"Reviewer removed from {count} records.")


unassign_reviewer.short_description = "Remove reviewer assignment"


class BulkAssignForm(forms.Form):
    """Form for bulk assignment of users to records"""

    transcriber = forms.ModelChoiceField(
        queryset=User.objects.filter(groups__name="Transcribers"),
        required=False,
        empty_label="-- Select Transcriber --",
        help_text="Assign a transcriber to selected records",
    )
    reviewer = forms.ModelChoiceField(
        queryset=User.objects.filter(groups__name="Reviewers"),
        required=False,
        empty_label="-- Select Reviewer --",
        help_text="Assign a reviewer to selected records",
    )
    status = forms.ChoiceField(
        choices=[("", "-- No Status Change --")]
        + CensusSchedule.TRANSCRIPTION_STATUS_CHOICES,
        required=False,
        help_text="Optionally change status for selected records",
    )


def bulk_assign_users(modeladmin, request, queryset):
    """Advanced bulk assignment action"""
    if request.POST.get("apply"):
        form = BulkAssignForm(request.POST)
        if form.is_valid():
            transcriber = form.cleaned_data["transcriber"]
            reviewer = form.cleaned_data["reviewer"]
            status = form.cleaned_data["status"]

            update_data = {}
            if transcriber:
                update_data["assigned_transcriber"] = transcriber
            if reviewer:
                update_data["assigned_reviewer"] = reviewer
            if status:
                update_data["transcription_status"] = status

            if update_data:
                count = queryset.update(**update_data)
                messages.success(request, f"Successfully updated {count} records.")
                # Redirect back to the changelist with success message
                return HttpResponseRedirect(
                    reverse("admin:census_censusschedule_changelist")
                )
            else:
                messages.warning(request, "No changes specified.")
        else:
            # Form has validation errors
            messages.error(request, "Please correct the errors below.")
    else:
        form = BulkAssignForm()

    return render(
        request,
        "admin/census/bulk_assign.html",
        {
            "form": form,
            "objects": queryset,
            "opts": modeladmin.model._meta,
            "title": "Bulk Assign Users and Status",
        },
    )


bulk_assign_users.short_description = "Bulk assign users/status to selected records"


def enabled_transcription_model_ids():
    return list(
        TranscriptionModel.objects.filter(enabled=True).values_list(
            "model_id", flat=True
        )
    )


@admin.register(TranscriptionModel)
class TranscriptionModelAdmin(ModelAdmin):
    """Reviewers can see the model catalog; only superusers can change it."""

    list_display = [
        "model_id",
        "enabled",
        "sort_order",
        "input_rate",
        "output_rate",
        "pricing_effective_date",
    ]
    list_editable = ["enabled", "sort_order"]
    fieldsets = [
        (None, {"fields": ["model_id", "enabled", "sort_order", "inference_config"]}),
        (
            "Batch pricing (USD per million tokens)",
            {
                "fields": [
                    "input_rate",
                    "output_rate",
                    "cache_creation_rate",
                    "cache_creation_1h_rate",
                    "cache_read_rate",
                    "pricing_effective_date",
                    "pricing_valid_through",
                    "pricing_source",
                ]
            },
        ),
    ]

    def has_module_permission(self, request):
        return is_reviewer(request.user)

    def has_view_permission(self, request, obj=None):
        return is_reviewer(request.user)

    def has_add_permission(self, request):
        return request.user.is_superuser

    def has_change_permission(self, request, obj=None):
        return request.user.is_superuser

    def has_delete_permission(self, request, obj=None):
        return request.user.is_superuser


class ClaudeTranscriptionRunForm(forms.Form):
    run_key = forms.SlugField(
        max_length=120,
        help_text="A permanent provenance key; it cannot be renamed later.",
    )
    model = forms.ChoiceField(
        help_text=(
            "The provider model used for every schedule in this run. Its Batch "
            "pricing and model-specific inference behavior are frozen with the run."
        )
    )
    pilot_size = forms.IntegerField(
        required=False,
        min_value=1,
        help_text=(
            "Optional. Queue only this many ready schedules as a smaller test. "
            "Leave blank to queue the complete ready selection."
        ),
    )
    confirmation_job_count = forms.IntegerField(
        required=False,
        min_value=1,
        label="Confirm planned job count",
        help_text=(
            "For a large run, type the exact number shown under Will queue. "
            "This confirms the campaign size; it is not a spending cap."
        ),
    )
    override_job_ceiling = forms.BooleanField(
        required=False,
        label="Override the emergency ceiling",
        help_text=(
            "This run is larger than the emergency per-run ceiling. Check this "
            "box to queue it anyway."
        ),
    )

    def __init__(self, *args, **kwargs):
        self.eligible_count = kwargs.pop("eligible_count", 0)
        super().__init__(*args, **kwargs)
        self.fields["model"].choices = [
            (model, model) for model in enabled_transcription_model_ids()
        ]
        self.fields["pilot_size"].max_value = settings.CLAUDE_TRANSCRIPTION_MAX_RUN_JOBS

    def clean(self):
        cleaned_data = super().clean()
        pilot_size = cleaned_data.get("pilot_size")
        planned_count = (
            min(self.eligible_count, pilot_size) if pilot_size else self.eligible_count
        )
        if (
            planned_count > settings.CLAUDE_TRANSCRIPTION_MAX_RUN_JOBS
            and not cleaned_data.get("override_job_ceiling")
        ):
            self.add_error(
                "override_job_ceiling",
                f"This run would queue {planned_count:,} jobs, above the emergency "
                f"ceiling of {settings.CLAUDE_TRANSCRIPTION_MAX_RUN_JOBS:,}. "
                "Check this box to queue it anyway.",
            )
        if (
            planned_count >= settings.CLAUDE_TRANSCRIPTION_LARGE_RUN_THRESHOLD
            and cleaned_data.get("confirmation_job_count") != planned_count
        ):
            self.add_error(
                "confirmation_job_count",
                f"Enter {planned_count:,} to confirm this large run.",
            )
        return cleaned_data


@admin.action(description="Queue selected schedules for Claude transcription")
def queue_claude_transcription(modeladmin, request, queryset):
    if not is_reviewer(request.user):
        modeladmin.message_user(
            request,
            "Only reviewers can launch paid transcription runs.",
            level=messages.ERROR,
        )
        return HttpResponseRedirect(reverse("admin:census_censusschedule_changelist"))

    selection = transcription_selection_summary(queryset)
    initial = {
        "run_key": timezone.now().strftime("claude-%Y%m%d-%H%M%S"),
        "model": next(iter(enabled_transcription_model_ids()), None),
    }
    form = ClaudeTranscriptionRunForm(
        request.POST if request.POST.get("apply") else None,
        initial=initial,
        eligible_count=selection["eligible_count"],
    )
    if request.POST.get("apply") and form.is_valid():
        try:
            run = launch_transcription_run(
                queryset=queryset,
                key=form.cleaned_data["run_key"],
                model=form.cleaned_data["model"],
                pilot_size=form.cleaned_data["pilot_size"],
                confirmed_job_count=form.cleaned_data["confirmation_job_count"],
                override_job_ceiling=form.cleaned_data["override_job_ceiling"],
                user=request.user,
            )
        except (LaunchError, ValidationError, IntegrityError) as exc:
            form.add_error(None, str(exc))
        else:
            modeladmin.message_user(
                request,
                f"Queued {run.metadata['schedule_count']} schedules in run {run.key}.",
            )
            return HttpResponseRedirect(
                reverse("admin:census_transcriptionrun_change", args=[run.pk])
            )

    selected = request.POST.getlist(helpers.ACTION_CHECKBOX_NAME)
    pricing_snapshots, pricing_errors = configured_pricing_snapshots(
        TranscriptionModel.pricing_catalog(),
        enabled_transcription_model_ids(),
    )
    return render(
        request,
        "admin/census/queue-claude-transcription.html",
        {
            "form": form,
            "objects": queryset[:100],
            "selected": selected,
            **selection,
            "select_across": request.POST.get("select_across", "0"),
            "opts": modeladmin.model._meta,
            "title": "Queue Claude transcription run",
            "application_revision": settings.APPLICATION_REVISION,
            "revision_configured": bool(settings.APPLICATION_REVISION),
            "transcription_enabled": settings.CLAUDE_TRANSCRIPTION_ENABLED,
            "worker_status": worker_status(),
            "prompt_version": CONTRACT_VERSION,
            "max_tokens": settings.CLAUDE_TRANSCRIPTION_MAX_TOKENS,
            "batch_size": settings.CLAUDE_TRANSCRIPTION_BATCH_SIZE,
            "max_run_jobs": settings.CLAUDE_TRANSCRIPTION_MAX_RUN_JOBS,
            "large_run_threshold": (settings.CLAUDE_TRANSCRIPTION_LARGE_RUN_THRESHOLD),
            "pricing_snapshots": pricing_snapshots,
            "pricing_errors": pricing_errors,
            "historical_cost_estimates": historical_cost_estimates(),
        },
    )


def _bulk_reconciliation_context(
    modeladmin,
    request,
    queryset,
    *,
    action_name,
    title,
    heading,
    explanation,
    warning,
    button_label,
    item_builder,
    eligible_count,
):
    total_count = queryset.count()
    items = [
        item_builder(schedule) for schedule in queryset.order_by("pk")[:100]
    ]
    if total_count <= len(items):
        eligible_count = sum(item["eligible"] for item in items)
    return {
        **modeladmin.admin_site.each_context(request),
        "opts": modeladmin.model._meta,
        "action_name": action_name,
        "title": title,
        "heading": heading,
        "explanation": explanation,
        "warning": warning,
        "button_label": button_label,
        "items": items,
        "total_count": total_count,
        "eligible_count": eligible_count,
        "skipped_count": total_count - eligible_count,
        "truncated": total_count > len(items),
        "selected": request.POST.getlist(helpers.ACTION_CHECKBOX_NAME),
        "select_across": request.POST.get("select_across", "0"),
        "notes": request.POST.get("notes", ""),
        "confirmation_error": (
            "Check the confirmation box before applying this action."
            if request.POST.get("apply")
            and request.POST.get("confirmed") != "yes"
            else ""
        ),
    }


def _bulk_action_messages(modeladmin, request, completed, skipped, action_label):
    if completed:
        modeladmin.message_user(
            request,
            f"{action_label} for {completed} schedule(s).",
            level=messages.SUCCESS,
        )
    if skipped:
        reasons = "; ".join(
            f"{reason} ({count})" for reason, count in skipped.items()
        )
        modeladmin.message_user(
            request,
            f"Skipped {sum(skipped.values())} schedule(s): {reasons}",
            level=messages.WARNING,
        )


@admin.action(description="Publish a transcription run")
def publish_transcription_run(modeladmin, request, queryset):
    """Start a background publication of one agent run over the selection."""
    if not is_reviewer(request.user):
        modeladmin.message_user(
            request,
            "Only reviewers can publish transcription runs.",
            level=messages.ERROR,
        )
        return HttpResponseRedirect(
            reverse("admin:census_censusschedule_changelist")
        )

    runs = list(
        TranscriptionRun.objects.filter(
            kind="agent", schedule_transcriptions__census_schedule__in=queryset
        )
        .distinct()
        .order_by("-created_at", "-pk")
    )
    run = next((run for run in runs if str(run.pk) == request.POST.get("run")), None)
    if run is not None and request.POST.get("start"):
        publication = start_publication(
            run=run,
            schedule_ids=queryset.order_by("pk").values_list("pk", flat=True),
            user=request.user,
        )
        return HttpResponseRedirect(
            reverse("admin:census_runpublication_change", args=[publication.pk])
        )

    return render(
        request,
        "admin/census/publish-run-start.html",
        {
            **modeladmin.admin_site.each_context(request),
            "opts": modeladmin.model._meta,
            "title": "Publish a transcription run",
            "runs": runs,
            "total_count": queryset.count(),
            "selected": request.POST.getlist(helpers.ACTION_CHECKBOX_NAME),
            "select_across": request.POST.get("select_across", "0"),
        },
    )


@admin.action(description="Restore previous canonical data")
def restore_previous_canonical_data(modeladmin, request, queryset):
    """Step each schedule back to its newest unreversed canonical state."""
    if not is_reviewer(request.user):
        modeladmin.message_user(
            request,
            "Only reviewers can restore canonical data.",
            level=messages.ERROR,
        )
        return HttpResponseRedirect(
            reverse("admin:census_censusschedule_changelist")
        )

    if request.POST.get("apply") and request.POST.get("confirmed") == "yes":
        completed = 0
        skipped = defaultdict(int)
        reviewer_notes = request.POST.get("notes", "").strip()
        for schedule in queryset.order_by("pk").iterator(chunk_size=100):
            snapshot = serialize_canonical(schedule)
            target = latest_reversible_reconciliation(schedule, snapshot)
            if target is None:
                skipped["no restorable canonical state"] += 1
                continue
            try:
                notes = f"Bulk-restored the state before reconciliation #{target.pk}."
                if reviewer_notes:
                    notes = f"{notes}\n{reviewer_notes}"
                rollback_reconciliation(
                    schedule_id=schedule.pk,
                    reviewer=request.user,
                    reconciliation_id=target.pk,
                    expected_fingerprint=canonical_fingerprint(snapshot),
                    notes=notes,
                )
            except ReconciliationError as exc:
                skipped[str(exc)] += 1
            else:
                completed += 1
        _bulk_action_messages(
            modeladmin,
            request,
            completed,
            skipped,
            "Restored previous canonical data",
        )
        return HttpResponseRedirect(
            reverse("admin:census_censusschedule_changelist")
        )

    def rollback_item(schedule):
        snapshot = serialize_canonical(schedule)
        target = latest_reversible_reconciliation(schedule, snapshot)
        if target is None:
            return {
                "schedule": schedule,
                "eligible": False,
                "detail": "No previous canonical data state available",
            }
        return {
            "schedule": schedule,
            "eligible": True,
            "detail": (
                f"Restore state before reconciliation #{target.pk} · "
                f"{target.get_outcome_display()}"
            ),
        }

    context = _bulk_reconciliation_context(
        modeladmin,
        request,
        queryset,
        action_name="restore_previous_canonical_data",
        title="Restore previous canonical data",
        heading="Step backward through reconciliation history",
        explanation=(
            "Each eligible schedule will return to the canonical data that existed "
            "immediately before its newest unreversed reconciliation."
        ),
        warning=(
            "The current canonical data will be replaced, but not erased from "
            "history. The restore itself is recorded as a new reconciliation event."
        ),
        button_label="Restore previous data",
        item_builder=rollback_item,
        eligible_count=queryset.filter(
            reconciliations__reverses__isnull=True,
            reconciliations__reversals__isnull=True,
        ).distinct().count(),
    )
    return render(request, "admin/census/bulk-reconciliation.html", context)


def _model_vendor(model_name):
    """Pick a glyph tint from the model name; unknown models stay neutral."""
    name = (model_name or "").casefold()
    if "claude" in name:
        return "anthropic"
    if "gemini" in name:
        return "google"
    return "model"


@admin.register(CensusSchedule)
class CensusScheduleAdmin(ModelAdmin):
    change_form_template = "admin/census/censusschedule/change_form.html"
    list_display = [
        "schedule_title_display",
        "schedule_id",
        "resource_id",
        "get_location_display",
        "transcription_status_display",
        "ai_status_display",
        "assigned_transcriber",
        "assigned_reviewer",
    ]
    search_fields = [
        "schedule_title",
        "schedule_id",
        "resource_id",
        "county__name",
        "county__state__name",
        "county__state__code",
        "populated_place__name",
        "schedule_denomination__name",
        "schedule_denomination__short_name",
        "assigned_transcriber__username",
        "assigned_transcriber__first_name",
        "assigned_transcriber__last_name",
        "assigned_reviewer__username",
        "assigned_reviewer__first_name",
        "assigned_reviewer__last_name",
        "transcription_notes",
    ]
    list_filter = [
        TranscriptionWorkflowFilter,
        AITranscriptionFilter,
        TranscriptionRunFilter,
        "transcription_status",
        AssignmentStatusFilter,
        "assigned_transcriber",
        "assigned_reviewer",
        "county__state",
        ("schedule_denomination", CensusScheduleDenominationFilter),
        CensusScheduleLocationFilter,
    ]
    actions = [
        # Status changes
        mark_unassigned,
        mark_assigned,
        mark_in_progress,
        mark_needs_review,
        mark_completed,
        # Assignments
        assign_to_me,
        unassign_transcriber,
        unassign_reviewer,
        bulk_assign_users,
        queue_claude_transcription,
        publish_transcription_run,
        restore_previous_canonical_data,
    ]
    ordering = ["title_sort_key", "pk"]

    class Media:
        js = ["js/admin_cascade_populated_place.js"]

    @admin.display(description="Schedule title", ordering="title_sort_key")
    def schedule_title_display(self, obj):
        return obj.schedule_title

    def get_actions(self, request):
        actions = super().get_actions(request)
        if is_transcriber_only(request.user):
            actions = {
                name: action
                for name, action in actions.items()
                if name in TRANSCRIBER_ACTIONS
            }
        return actions

    def get_readonly_fields(self, request, obj=None):
        readonly_fields = list(super().get_readonly_fields(request, obj))
        if is_transcriber_only(request.user):
            readonly_fields.extend(
                [
                    "transcription_status",
                    "assigned_transcriber",
                    "assigned_reviewer",
                ]
            )
        return readonly_fields

    def get_urls(self):
        """Add custom URLs for data analysis"""
        urls = super().get_urls()
        custom_urls = [
            path(
                "schedule-gap-analysis/",
                self.admin_site.admin_view(self.schedule_gap_analysis_view),
                name="census_schedule_gap_analysis",
            ),
            path(
                "missing-county-analysis/",
                self.admin_site.admin_view(self.missing_county_analysis_view),
                name="census_schedule_missing_county_analysis",
            ),
            path(
                "location-export/",
                self.admin_site.admin_view(self.location_export_view),
                name="census_schedule_location_export",
            ),
            path(
                "<path:object_id>/compare-transcriptions/",
                self.admin_site.admin_view(self.compare_transcriptions_view),
                name="census_censusschedule_compare_transcriptions",
            ),
        ]
        return custom_urls + urls

    def changeform_view(self, request, object_id=None, form_url="", extra_context=None):
        extra_context = extra_context or {}
        obj = self.get_object(request, object_id) if object_id else None
        reviewer_mode = is_reviewer(request.user)
        extra_context["reviewer_mode"] = reviewer_mode
        extra_context["show_transcription_comparison"] = bool(
            obj
            and (reviewer_mode or self.has_change_permission(request, obj))
            and ScheduleTranscription.objects.filter(census_schedule=obj).exists()
        )
        if obj:
            extra_context["next_schedule"] = self._next_assigned_schedule(
                request, obj, reviewer_mode
            )
        return super().changeform_view(
            request,
            object_id=object_id,
            form_url=form_url,
            extra_context=extra_context,
        )

    def compare_transcriptions_view(self, request, object_id):
        """Preview and apply one reconciliation decision.

        Reviewers approve; transcribers submit their assigned record for review.
        """
        reviewer_mode = is_reviewer(request.user)
        schedule = get_object_or_404(
            self.get_queryset(request).select_related(
                "county__state",
                "populated_place__county__state",
                "schedule_denomination",
            ),
            pk=object_id,
        )
        if not reviewer_mode and not self.has_change_permission(request, schedule):
            raise PermissionDenied
        # Newest AI run first: it is the primary source fields default to.
        transcriptions = sorted(
            schedule.transcriptions.select_related("run"),
            key=lambda source: (
                source.run.kind != "agent",
                -source.created_at.timestamp(),
                -source.pk,
            ),
        )
        if request.method == "POST":
            # Reconcile exactly the sources the reviewer was shown.
            shown = set(request.POST.get("sources", "").split(","))
            transcriptions = [t for t in transcriptions if str(t.pk) in shown]

        jobs = {
            job.run_id: job
            for job in schedule.transcription_jobs.filter(
                state=TranscriptionJob.State.SUCCEEDED
            ).select_related("run")
        }
        reconciliation_error = ""
        can_apply = bool(transcriptions)
        posted_decisions = self._reconciliation_decisions(request)
        try:
            # Draft-level field problems (validate=False) must not block the
            # display or disable Apply: the reviewer's actual mixed selection
            # is what gets validated below, on POST. Only candidate-level
            # errors (unsupported contract/kind) should still disable it.
            preview = build_reconciliation_preview(
                schedule, transcriptions, validate=False
            )
        except ReconciliationError as exc:
            preview = build_reconciliation_preview(schedule, validate=False)
            reconciliation_error = str(exc)
            can_apply = False
        comparison = preview["comparison"]

        if request.method == "POST":
            if not can_apply:
                if not reconciliation_error:
                    reconciliation_error = "There is no transcription to reconcile."
            else:
                try:
                    preview = build_reconciliation_preview(
                        schedule,
                        transcriptions,
                        decisions=posted_decisions,
                        mixed=True,
                    )
                except ReconciliationError as exc:
                    reconciliation_error = str(exc)
                else:
                    reconciliation_error = ""
                    comparison = preview["comparison"]

            if (
                not reconciliation_error
                and request.POST.get("confirmed") != "yes"
            ):
                reconciliation_error = (
                    "Confirm that you reviewed the source image and proposed data."
                )
            elif not reconciliation_error:
                try:
                    reconciliation = apply_reconciliation(
                        schedule_id=schedule.pk,
                        reviewer=request.user,
                        expected_fingerprint=request.POST.get(
                            "expected_fingerprint", ""
                        ),
                        transcription_ids=[t.pk for t in transcriptions],
                        notes=request.POST.get("notes", ""),
                        decisions=posted_decisions,
                        approve=reviewer_mode,
                        allow_removals=reviewer_mode,
                    )
                except ReconciliationError as exc:
                    reconciliation_error = str(exc)
                else:
                    self.message_user(
                        request,
                        f"Reconciliation #{reconciliation.pk} applied; "
                        f"{schedule} is "
                        f"{'approved' if reviewer_mode else 'ready for review'}.",
                        level=messages.SUCCESS,
                    )
                    return HttpResponseRedirect(
                        reverse(
                            "admin:census_censusschedule_change",
                            args=[schedule.pk],
                        )
                    )

        sources = {"canonical": self._comparison_source_details(schedule, "canonical", None, None)}
        for transcription in transcriptions:
            details = self._comparison_source_details(
                schedule,
                str(transcription.pk),
                transcription,
                jobs.get(transcription.run_id),
            )
            details["error"] = preview["source_errors"].get(details["ref"], "")
            sources[details["ref"]] = details
        for section in comparison["sections"]:
            for row in section["rows"]:
                for option in row.get("options", ()):
                    option["source"] = sources[option["ref"]]
        try:
            image_url = schedule.original_image.url if schedule.original_image else ""
        except ValueError:
            image_url = ""

        context = {
            **self.admin_site.each_context(request),
            "title": (
                f"Reconcile and approve: {schedule}"
                if reviewer_mode
                else f"Reconcile and submit: {schedule}"
            ),
            "reviewer_mode": reviewer_mode,
            "opts": self.model._meta,
            "schedule": schedule,
            "image_url": image_url,
            "sources": list(sources.values()),
            "source_ids": ",".join(str(t.pk) for t in transcriptions),
            "comparison": comparison,
            "form": schedule_form_layout(comparison["sections"]),
            "place_options": (
                schedule.county.places.select_related("county__state")
                .order_by("name")
                if schedule.county_id
                else []
            ),
            "preview": preview,
            "reconciliation_error": reconciliation_error,
            "can_apply": can_apply,
            "next_schedule": self._next_assigned_schedule(
                request, schedule, reviewer_mode
            ),
            "recent_reconciliations": schedule.reconciliations.select_related(
                "reviewer"
            )[:5],
        }
        return render(
            request,
            "admin/census/censusschedule/compare-transcriptions.html",
            context,
        )

    @staticmethod
    def _next_assigned_schedule(request, current, reviewer_mode):
        """The user's next record waiting on them that has sources to reconcile."""
        if reviewer_mode:
            waiting = {"assigned_reviewer": request.user, "transcription_status": "needs_review"}
        else:
            waiting = {
                "assigned_transcriber": request.user,
                "transcription_status__in": ("assigned", "in_progress"),
            }
        return (
            CensusSchedule.objects.filter(transcriptions__isnull=False, **waiting)
            .exclude(pk=current.pk)
            .distinct()
            .order_by("pk")
            .first()
        )

    @staticmethod
    def _reconciliation_decisions(request):
        prefix = "choice__"
        decisions = {}
        for key, value in request.POST.items():
            if not key.startswith(prefix):
                continue
            decision_key = key.removeprefix(prefix)
            if value == "edited":
                decisions[decision_key] = {
                    "source": "edited",
                    "base": request.POST.get(
                        f"edit_base__{decision_key}", ""
                    ),
                    "value": request.POST.get(f"edit__{decision_key}", ""),
                }
            else:
                decisions[decision_key] = value
        return decisions

    @staticmethod
    def _comparison_source_details(schedule, source_ref, source, job):
        if not source_ref:
            return None
        if source_ref == "canonical":
            return {
                "ref": "canonical",
                "heading": "Current record",
                "subtitle": (
                    f"Live structured data · "
                    f"{schedule.get_transcription_status_display()}"
                ),
                "detail": "Approval target",
                "icon": "human",
                "vendor": "human",
                "tooltip": (
                    "Current record · "
                    f"{schedule.get_transcription_status_display()}"
                ),
                "job": None,
                "raw_json": json.dumps(
                    serialize_canonical(schedule),
                    indent=2,
                    sort_keys=True,
                    default=str,
                ),
            }
        metadata = source.run.metadata
        return {
            "ref": str(source.pk),
            "object": source,
            "run": source.run,
            "heading": source.run.key,
            "subtitle": (
                f"{source.run.get_kind_display()} · "
                f"{source.created_at:%b %d, %Y %H:%M}"
            ),
            "detail": " · ".join(
                value
                for value in (
                    metadata.get("model", ""),
                    metadata.get("contract_version", ""),
                )
                if value
            ),
            "model": metadata.get("model", ""),
            "contract_version": metadata.get("contract_version", ""),
            "icon": "robot" if source.run.kind == "agent" else "human",
            "vendor": (
                _model_vendor(metadata.get("model", ""))
                if source.run.kind == "agent"
                else "human"
            ),
            "tooltip": " · ".join(
                value
                for value in (
                    source.run.get_kind_display(),
                    metadata.get("model", ""),
                    source.run.key,
                    f"{source.created_at:%b %d, %Y %H:%M}",
                )
                if value
            ),
            "job": job,
            "raw_json": source_raw_json(source),
        }

    def schedule_gap_analysis_view(self, request):
        """View to analyze gaps in schedule IDs by denomination"""
        # Get all census schedules with their related religious bodies
        schedules_with_denominations = (
            CensusSchedule.objects.select_related()
            .prefetch_related("church_details__denomination")
            .filter(church_details__isnull=False)
            .distinct()
        )

        # Group by denomination and analyze gaps
        denomination_gaps = defaultdict(
            lambda: {
                "schedules": [],
                "gaps": [],
                "denomination_name": "",
                "total_count": 0,
            }
        )

        for schedule in schedules_with_denominations:
            for religious_body in schedule.church_details.all():
                if religious_body.denomination:
                    denom_id = religious_body.denomination.id
                    denomination_gaps[denom_id]["denomination_name"] = (
                        religious_body.denomination.name
                    )
                    denomination_gaps[denom_id]["schedules"].append(
                        {
                            "schedule_id": schedule.schedule_id,
                            "schedule_title": schedule.schedule_title,
                            "resource_id": schedule.resource_id,
                        }
                    )

        # Analyze gaps for each denomination
        gap_analysis = []
        for denom_id, data in denomination_gaps.items():
            schedules = data["schedules"]
            denomination_name = data["denomination_name"]

            # Extract numeric parts from schedule IDs and sort
            numeric_ids = []
            non_numeric_ids = []

            for schedule in schedules:
                schedule_id = schedule["schedule_id"]
                # Try to extract numbers from schedule ID
                numbers = re.findall(r"\d+", schedule_id)
                if numbers:
                    # Take the first/main number found
                    numeric_ids.append(
                        {
                            "numeric_id": int(numbers[0]),
                            "original_id": schedule_id,
                            "schedule": schedule,
                        }
                    )
                else:
                    non_numeric_ids.append(schedule)

            # Sort by numeric ID
            numeric_ids.sort(key=lambda x: x["numeric_id"])

            # Find gaps in the sequence
            gaps = []
            if len(numeric_ids) > 1:
                for i in range(len(numeric_ids) - 1):
                    current = numeric_ids[i]["numeric_id"]
                    next_id = numeric_ids[i + 1]["numeric_id"]
                    if next_id - current > 1:
                        gaps.append(
                            {
                                "after": current,
                                "before": next_id,
                                "missing_range": list(range(current + 1, next_id)),
                            }
                        )

            gap_analysis.append(
                {
                    "denomination_name": denomination_name,
                    "denomination_id": denom_id,
                    "total_schedules": len(schedules),
                    "numeric_schedules": len(numeric_ids),
                    "non_numeric_schedules": len(non_numeric_ids),
                    "sorted_schedules": numeric_ids,
                    "non_numeric_ids": non_numeric_ids,
                    "gaps": gaps,
                    "gap_count": len(gaps),
                }
            )

        # Sort by denomination name
        gap_analysis.sort(key=lambda x: x["denomination_name"])

        context = {
            "title": "Schedule ID Gap Analysis by Denomination",
            "gap_analysis": gap_analysis,
            "opts": self.model._meta,
        }

        return render(request, "admin/census/schedule_gap_analysis.html", context)

    def missing_county_analysis_view(self, request):
        """View to analyze census schedules missing county information"""

        # Get all census schedules with their location hierarchy
        all_schedules = CensusSchedule.objects.select_related(
            "county__state", "populated_place"
        ).prefetch_related("church_details__denomination")

        # Categorize schedules by location status
        schedules_with_county = []
        schedules_missing_location = []
        schedules_missing_county = []

        # Group by state for easier analysis
        state_analysis = defaultdict(
            lambda: {
                "state_name": "",
                "total_schedules": 0,
                "with_county": 0,
                "missing_location": 0,
                "missing_county": 0,
                "blank_county": 0,
                "counties_represented": set(),
                "schedules_by_county": defaultdict(list),
            }
        )

        no_state_schedules = {
            "missing_location": [],
            "missing_county": [],
            "blank_county": [],
        }

        for schedule in all_schedules:
            if schedule.county:
                state_code = (
                    schedule.county.state.code if schedule.county.state else None
                )
                county_name = schedule.county.name

                schedules_with_county.append(
                    {
                        "schedule": schedule,
                        "county": county_name,
                    }
                )

                if state_code:
                    state_analysis[state_code]["state_name"] = state_code
                    state_analysis[state_code]["with_county"] += 1
                    state_analysis[state_code]["counties_represented"].add(county_name)
                    state_analysis[state_code]["schedules_by_county"][
                        county_name
                    ].append(schedule)
                    state_analysis[state_code]["total_schedules"] += 1
            else:
                # No county assigned — check if we have any state info at all
                if schedule.populated_place:
                    # Has a place but no county (shouldn't happen, but handle it)
                    schedules_missing_county.append(
                        {
                            "schedule": schedule,
                            "issue": "Populated place set but no county",
                        }
                    )
                    no_state_schedules["missing_county"].append(schedule)
                else:
                    schedules_missing_location.append(
                        {
                            "schedule": schedule,
                            "issue": "No county or populated place assigned",
                        }
                    )
                    no_state_schedules["missing_location"].append(schedule)

        # Convert state analysis to list and sort
        state_summary = []
        for state_code, data in state_analysis.items():
            data["counties_represented"] = list(data["counties_represented"])
            data["counties_represented"].sort()
            data["county_count"] = len(data["counties_represented"])
            state_summary.append(data)

        state_summary.sort(key=lambda x: x["state_name"])

        # Overall statistics
        total_schedules = all_schedules.count()
        total_with_county = len(schedules_with_county)
        total_missing_location = len(schedules_missing_location)
        total_missing_county = len(schedules_missing_county)
        total_blank_county = 0
        total_issues = total_missing_location + total_missing_county

        context = {
            "title": "Missing County Analysis",
            "total_schedules": total_schedules,
            "total_with_county": total_with_county,
            "total_missing_location": total_missing_location,
            "total_missing_county": total_missing_county,
            "total_blank_county": total_blank_county,
            "total_issues": total_issues,
            "completion_percentage": (
                round((total_with_county / total_schedules) * 100, 1)
                if total_schedules > 0
                else 0
            ),
            "state_summary": state_summary,
            "schedules_missing_location": schedules_missing_location[
                :50
            ],  # Limit for performance
            "schedules_missing_county": schedules_missing_county[:50],
            "schedules_with_blank_county": [],
            "no_state_schedules": no_state_schedules,
            "opts": self.model._meta,
        }

        return render(request, "admin/census/missing_county_analysis.html", context)

    readonly_fields = [
        "datascribe_omeka_item_id",
        "datascribe_item_id",
        "datascribe_record_id",
        "datascribe_original_image_path",
        "omeka_storage_id",
        # "image_preview",
    ]

    fieldsets = [
        (
            "Schedule Information",
            {
                "fields": [
                    "resource_id",
                    "schedule_title",
                    "schedule_id",
                    "box",
                    "notes",
                ]
            },
        ),
        (
            "Location & Denomination",
            {
                "fields": [
                    "county",
                    "populated_place",
                    "schedule_denomination",
                ],
                "description": "Primary location and denomination for this schedule.",
            },
        ),
        (
            "Respondent",
            {
                "fields": [
                    "respondent_name",
                    "respondent_title",
                    "respondent_po_address",
                    "respondent_date_signed",
                ],
                "description": "Person who signed and furnished the information on the form.",
            },
        ),
        (
            "Form Details",
            {
                "fields": [
                    "num_assistant_pastors",
                    "date_received",
                    "district_stamp",
                    "denomination_code_stamp",
                    "marginalia",
                    "ai_notes",
                ],
                "description": "Census Bureau stamps, marginalia, and transcriber notes.",
            },
        ),
        (
            "Project Management",
            {
                "fields": [
                    "transcription_status",
                    "assigned_transcriber",
                    "assigned_reviewer",
                    "transcription_notes",
                ]
            },
        ),
        (
            "Image",
            {
                "fields": [
                    "original_image",
                    # "image_preview",
                ]
            },
        ),
        (
            "DataScribe Reference",
            {
                "fields": [
                    "datascribe_omeka_item_id",
                    "datascribe_item_id",
                    "datascribe_record_id",
                    "datascribe_original_image_path",
                    "omeka_storage_id",
                ],
            },
        ),
    ]
    autocomplete_fields = ["county", "populated_place", "schedule_denomination"]
    inlines = [
        ReligiousBodyInline,
        MembershipInline,
        ClergyInline,
        ScheduleTranscriptionInline,
    ]

    def get_fieldsets(self, request, obj=None):
        """Restrict Project Management fields for transcribers."""
        fieldsets = super().get_fieldsets(request, obj)
        if is_transcriber_only(request.user):
            return [
                (
                    (name, opts)
                    if name != "Project Management"
                    else (
                        name,
                        {
                            **opts,
                            "fields": ["transcription_status", "transcription_notes"],
                        },
                    )
                )
                for name, opts in fieldsets
            ]
        return fieldsets

    def location_export_view(self, request):
        """View to filter and export census schedules by location"""
        # Get all unique populated places with census schedules
        places = (
            PopulatedPlace.objects.filter(census_schedules__isnull=False)
            .distinct()
            .select_related("county__state")
            .order_by("county__state__code", "county__name", "name")
        )

        # Organize places by state for better display
        places_by_state = defaultdict(list)
        for place in places:
            state = (
                place.county.state.code
                if place.county and place.county.state
                else "Unknown"
            )
            places_by_state[state].append(place)

        # Sort states
        sorted_states = sorted(places_by_state.items())

        if request.method == "POST":
            place_id = request.POST.get("place_id")
            export_format = request.POST.get("export_format", "xlsx")

            if not place_id:
                messages.error(request, "Please select a location.")
                return HttpResponseRedirect(request.path)

            # Get the populated place
            try:
                place = PopulatedPlace.objects.select_related("county__state").get(
                    pk=place_id
                )
            except PopulatedPlace.DoesNotExist:
                messages.error(request, "Location not found.")
                return HttpResponseRedirect(request.path)

            # Get all census schedules for this populated place
            schedules = (
                CensusSchedule.objects.filter(populated_place=place)
                .select_related("county__state", "populated_place")
                .prefetch_related(
                    "church_details__denomination",
                    "membership_details",
                    "clergy",
                )
                .distinct()
            )

            # Export the data
            resource = CensusScheduleResource()
            dataset = resource.export(schedules)

            # Generate filename
            county_name = place.county.name if place.county else "Unknown"
            state_code = (
                place.county.state.code
                if place.county and place.county.state
                else "Unknown"
            )
            location_str = f"{place.name}_{county_name}_{state_code}".replace(" ", "_")
            filename = f"census_schedules_{location_str}"

            # Return appropriate response based on format
            if export_format == "csv":
                response = HttpResponse(dataset.csv, content_type="text/csv")
                response["Content-Disposition"] = (
                    f'attachment; filename="{filename}.csv"'
                )
            elif export_format == "json":
                response = HttpResponse(dataset.json, content_type="application/json")
                response["Content-Disposition"] = (
                    f'attachment; filename="{filename}.json"'
                )
            else:  # xlsx
                response = HttpResponse(
                    dataset.xlsx,
                    content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                )
                response["Content-Disposition"] = (
                    f'attachment; filename="{filename}.xlsx"'
                )

            return response

        context = {
            **self.admin_site.each_context(request),
            "title": "Export Census Schedules by Location",
            "places_by_state": sorted_states,
            "opts": self.model._meta,
        }

        return render(request, "admin/census/location_export.html", context)

    def transcription_status_display(self, obj):
        """Display status with consistent admin badge styling."""
        status_class = obj.transcription_status.replace("_", "-")
        return format_html(
            '<span class="status-badge status-{}">{}</span>',
            status_class,
            obj.get_transcription_status_display(),
        )

    transcription_status_display.short_description = "Status"

    @admin.display(description="AI status", ordering="_ai_status")
    def ai_status_display(self, obj):
        status = obj._ai_status
        return format_html(
            '<span class="status-badge status-{}">{}</span>',
            status.replace("_", "-"),
            AI_STATUS_LABELS[status],
        )

    @admin.display(description="County")
    def get_location_display(self, obj):
        """Display location from county/state hierarchy"""
        if obj.populated_place:
            return str(obj.populated_place)
        elif obj.county:
            return str(obj.county)
        return "-"

    def get_queryset(self, request):
        """Filter records based on user permissions and optimize queries"""
        qs = super().get_queryset(request)
        qs = with_ai_status(qs)

        # Optimize foreign key lookups (including new location hierarchy)
        qs = qs.select_related(
            "assigned_transcriber",
            "assigned_reviewer",
            "county",
            "county__state",
            "populated_place",
            "populated_place__county",
            "schedule_denomination",
        )

        # Prefetch related inlines to reduce queries
        qs = qs.prefetch_related(
            "church_details",
            "church_details__denomination",
            "membership_details",
            "membership_details__religious_body",
            "clergy",
        )

        # If user is ONLY in Transcribers group (student transcriber), only show their assigned records
        # Superusers and users in multiple groups (like admins) see all records
        if is_transcriber_only(request.user):
            return qs.filter(
                models.Q(assigned_transcriber=request.user)
                | models.Q(assigned_reviewer=request.user)
            )

        return qs

    def has_delete_permission(self, request, obj=None):
        """Hide delete button on change form; only superusers can delete."""
        if obj is not None and not request.user.is_superuser:
            return False
        if request.user.groups.filter(name="Transcribers").exists():
            return False
        return super().has_delete_permission(request, obj)

    def has_change_permission(self, request, obj=None):
        if (
            obj is not None
            and is_transcriber_only(request.user)
            and obj.transcription_status in LOCKED_FOR_TRANSCRIBERS
        ):
            return False
        return super().has_change_permission(request, obj)

    def save_model(self, request, obj, form, change):
        """Auto-set status when students save their work"""
        if (
            is_transcriber_only(request.user)
            and change
            and obj.transcription_status == "assigned"
        ):
            obj.transcription_status = "in_progress"

        super().save_model(request, obj, form, change)

    # def image_thumbnail(self, obj):
    #     """Display small thumbnail in list view"""
    #     if obj.original_image:
    #         try:
    #             return format_html(
    #                 '<img src="{}" style="width: 50px; height: 38px; object-fit: cover;" />',
    #                 obj.admin_thumbnail.url
    #             )
    #         except:
    #             return "Image error"
    #     return "No image"
    # image_thumbnail.short_description = "Image"

    # def image_preview(self, obj):
    #     """Display medium-sized preview in detail view"""
    #     if obj.original_image:
    #         try:
    #             return format_html(
    #                 '<img src="{}" style="max-width: 400px; max-height: 300px;" /><br>'
    #                 '<a href="{}" target="_blank">View full size</a>',
    #                 obj.thumbnail_medium.url,
    #                 obj.original_image.url
    #             )
    #         except:
    #             return format_html(
    #                 '<a href="{}" target="_blank">View image</a><br>'
    #                 '(Thumbnail generation failed)',
    #                 obj.original_image.url
    #             )
    #     return "No image uploaded"
    # image_preview.short_description = "Image Preview"

    history_list_display = ["changed_fields"]


@admin.register(Clergy)
class ClergyAdmin(ModelAdmin):
    list_display = [
        "name",
        "is_assistant",
        "serving_congregation_display",
        "college",
        "theological_seminary",
        "num_other_churches_served",
    ]
    list_filter = ["is_assistant"]
    search_fields = ["name", "college", "theological_seminary"]

    def get_queryset(self, request):
        """Optimize queries for list display"""
        qs = super().get_queryset(request)
        return qs.select_related("census_schedule")

    fieldsets = [
        (
            "Basic Information",
            {"fields": ["name", "is_assistant", "serving_congregation"]},
        ),
        ("Education", {"fields": ["college", "theological_seminary"]}),
        ("Service Details", {"fields": ["num_other_churches_served"]}),
    ]

    def serving_congregation_display(self, obj):
        return obj.serving_congregation

    serving_congregation_display.short_description = "Serving Congregation"
    serving_congregation_display.boolean = True

    history_list_display = ["changed_fields"]


@admin.register(ReligiousBody)
class ReligiousBodyAdmin(ModelAdmin):
    list_display = [
        "name",
        "denomination",
        "census_record",
        "get_schedule_location",
        "num_edifices",
        "edifice_value",
    ]
    list_filter = [
        "denomination",
        "census_record__county__state",
    ]
    search_fields = [
        "name",
        "address",
        "denomination__name",
        "denomination__short_name",
        "census_record__schedule_title",
        "census_record__schedule_id",
        "census_record__county__name",
        "census_record__county__state__name",
        "census_record__county__state__code",
        "census_record__populated_place__name",
    ]
    autocomplete_fields = ["denomination", "census_record"]

    readonly_fields = [
        "geocode_status",
        "geocoded_at",
        "created_at",
        "updated_at",
    ]

    @admin.display(description="Location")
    def get_schedule_location(self, obj):
        """Display location from the parent CensusSchedule"""
        if obj.census_record:
            if obj.census_record.populated_place:
                return str(obj.census_record.populated_place)
            elif obj.census_record.county:
                return str(obj.census_record.county)
        return "-"

    def get_queryset(self, request):
        """Optimize queries for list display"""
        qs = super().get_queryset(request)
        return qs.select_related(
            "denomination",
            "census_record",
            "census_record__county",
            "census_record__county__state",
            "census_record__populated_place",
        )

    def get_search_results(self, request, queryset, search_term):
        """Optimize autocomplete search"""
        queryset, use_distinct = super().get_search_results(
            request, queryset, search_term
        )
        # Limit autocomplete results for performance
        if "autocomplete" in request.path:
            queryset = queryset[:50]
        return queryset, use_distinct

    fieldsets = [
        (
            "Basic Information",
            {
                "fields": [
                    "census_record",
                    "name",
                    "denomination",
                    "census_code",
                    "division",
                ]
            },
        ),
        (
            "Street Address",
            {
                "fields": [
                    "address",
                    "urban_rural_code",
                ],
                "description": "Street-level address for this specific church. County/city location is set on the Census Schedule.",
            },
        ),
        (
            "Geocoding (Auto-populated)",
            {
                "fields": [
                    "latitude",
                    "longitude",
                    "geocode_status",
                    "geocoded_at",
                ],
                "classes": ["collapse"],
            },
        ),
        (
            "Property Details",
            {
                "fields": [
                    "num_edifices",
                    "edifice_value",
                    "edifice_debt",
                    "has_pastors_residence",
                    "residence_value",
                    "residence_debt",
                ]
            },
        ),
        (
            "Finances",
            {
                "fields": [
                    "expenses",
                    "benevolences",
                    "total_expenditures",
                ]
            },
        ),
    ]

    history_list_display = ["changed_fields"]


@admin.register(Membership)
class MembershipAdmin(ModelAdmin):
    list_display = [
        "religious_body",
        "census_record",
        "total_members_by_sex",
        "total_members_by_age",
        "male_members",
        "female_members",
    ]
    list_filter = ["census_record__transcription_status"]
    search_fields = ["religious_body__name", "census_record__schedule_title"]

    def get_queryset(self, request):
        """Optimize queries for list display"""
        qs = super().get_queryset(request)
        return qs.select_related("religious_body", "census_record")

    fieldsets = [
        (
            "Record Information",
            {
                "fields": [
                    "census_record",
                    "religious_body",
                ]
            },
        ),
        (
            "Membership by Gender",
            {
                "fields": [
                    "male_members",
                    "female_members",
                    "total_members_by_sex",
                ]
            },
        ),
        (
            "Membership by Age",
            {
                "fields": [
                    "members_under_13",
                    "members_13_and_older",
                    "total_members_by_age",
                ]
            },
        ),
        (
            "Sunday School",
            {
                "fields": [
                    "sunday_school_num_officers_teachers",
                    "sunday_school_num_scholars",
                ]
            },
        ),
        (
            "Vacation Bible School",
            {
                "fields": [
                    "vbs_num_officers_teachers",
                    "vbs_num_scholars",
                ]
            },
        ),
        (
            "Weekday Religious School",
            {
                "fields": [
                    "weekday_num_officers_teachers",
                    "weekday_num_scholars",
                ]
            },
        ),
        (
            "Parochial School",
            {
                "fields": [
                    "parochial_num_administrators",
                    "parochial_num_elementary_teachers",
                    "parochial_num_secondary_teachers",
                    "parochial_num_elementary_scholars",
                    "parochial_num_secondary_scholars",
                ]
            },
        ),
    ]

    def geocode_status_display(self, obj):
        """Display geocoding status with color coding."""
        if obj.geocode_status == "success":
            return "✓ Geocoded"
        elif obj.geocode_status == "failed":
            return "✗ Failed"
        elif obj.geocode_status == "pending":
            return "Pending"
        elif obj.geocode_status == "skipped":
            return "− Skipped"
        return "− Not Attempted"

    geocode_status_display.short_description = "Geocode Status"

    history_list_display = ["changed_fields"]
