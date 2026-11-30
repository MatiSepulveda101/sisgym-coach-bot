from django.contrib import admin

from accounts.admin import PreservedAdminMixin

from .models import (
    PlannedExercise,
    PlannedSession,
    PlannedSet,
    PlanRevision,
    RoutineTemplate,
    TemplateExercise,
    TemplateSession,
    TemplateSet,
    TrainingPlan,
)


@admin.register(RoutineTemplate)
class RoutineTemplateAdmin(PreservedAdminMixin, admin.ModelAdmin):
    list_display = ("name", "owner", "mesocycle_phase", "target_days_per_week", "is_active")
    list_filter = ("mesocycle_phase", "is_active")
    search_fields = ("name", "owner__display_name")
    readonly_fields = ("id", "created_at", "updated_at")


@admin.register(TrainingPlan)
class TrainingPlanAdmin(PreservedAdminMixin, admin.ModelAdmin):
    list_display = ("name", "athlete", "status", "mesocycle_phase", "starts_on", "ends_on", "created_by")
    list_filter = ("status", "mesocycle_phase")
    search_fields = ("name", "athlete__user__email")
    readonly_fields = ("id", "created_at", "updated_at")


@admin.register(PlanRevision)
class PlanRevisionAdmin(PreservedAdminMixin, admin.ModelAdmin):
    list_display = ("plan", "version", "status", "published_at", "created_by")
    list_filter = ("status",)
    readonly_fields = ("id", "created_at", "published_at")


@admin.register(PlannedSession)
class PlannedSessionAdmin(PreservedAdminMixin, admin.ModelAdmin):
    list_display = ("name", "plan_revision", "position", "scheduled_date", "superseded_at")
    readonly_fields = ("id", "logical_key", "edit_version", "last_operation_key", "superseded_at", "updated_at")
