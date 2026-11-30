from django.contrib import admin

from accounts.admin import PreservedAdminMixin

from .models import WorkoutExercise, WorkoutSession, WorkoutSet, WorkoutSetCorrection


@admin.register(WorkoutSession)
class WorkoutSessionAdmin(PreservedAdminMixin, admin.ModelAdmin):
    list_display = ("athlete", "display_title", "status", "started_at", "ended_at", "session_rpe", "source")
    list_filter = ("status", "source")
    search_fields = ("athlete__user__email", "title")
    readonly_fields = ("id", "request_key", "created_at", "updated_at")


@admin.register(WorkoutExercise)
class WorkoutExerciseAdmin(PreservedAdminMixin, admin.ModelAdmin):
    list_display = ("workout_session", "actual_exercise", "planned_exercise", "position", "status")
    readonly_fields = ("id",)


@admin.register(WorkoutSet)
class WorkoutSetAdmin(PreservedAdminMixin, admin.ModelAdmin):
    list_display = ("workout_exercise", "position", "set_type", "actual_reps", "actual_load_kg", "actual_rir", "status", "correction_version")
    list_filter = ("set_type", "status")
    readonly_fields = ("id", "request_key", "created_at", "updated_at")


@admin.register(WorkoutSetCorrection)
class WorkoutSetCorrectionAdmin(PreservedAdminMixin, admin.ModelAdmin):
    list_display = ("workout_set", "version", "correction_reason", "corrected_by", "corrected_at")
    readonly_fields = ("id", "corrected_at")
