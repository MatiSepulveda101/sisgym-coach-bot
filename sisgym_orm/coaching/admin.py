from django.contrib import admin

from accounts.admin import PreservedAdminMixin

from .models import (
    AthleteContext,
    AthleteGoal,
    CoachObservation,
    CoachingRelationship,
    ContextAvailableDay,
    ContextEquipment,
    DataAccessGrant,
)


class DataAccessGrantInline(admin.TabularInline):
    model = DataAccessGrant
    extra = 0
    can_delete = False
    fields = ("category", "can_view", "can_edit", "granted_by", "granted_at", "revoked_by", "revoked_at", "revocation_reason")
    readonly_fields = ("granted_by", "granted_at", "revoked_by", "revoked_at", "created_at", "updated_at")


class ContextAvailableDayInline(admin.TabularInline):
    model = ContextAvailableDay
    extra = 0
    can_delete = False


class ContextEquipmentInline(admin.TabularInline):
    model = ContextEquipment
    extra = 0
    can_delete = False


@admin.register(CoachingRelationship)
class CoachingRelationshipAdmin(PreservedAdminMixin, admin.ModelAdmin):
    list_display = ("coach", "athlete", "status", "invited_by", "invited_at", "accepted_at", "ended_at")
    list_filter = ("status",)
    search_fields = ("coach__display_name", "coach__user__email", "athlete__user__email", "athlete__user__first_name")
    readonly_fields = ("id", "created_at", "updated_at")
    autocomplete_fields = ("coach", "athlete", "invited_by", "responded_by", "ended_by")
    inlines = (DataAccessGrantInline,)


@admin.register(DataAccessGrant)
class DataAccessGrantAdmin(PreservedAdminMixin, admin.ModelAdmin):
    list_display = ("relationship", "category", "can_view", "can_edit", "granted_by", "granted_at", "revoked_at")
    list_filter = ("category", "can_view", "can_edit")
    search_fields = ("relationship__coach__display_name", "relationship__athlete__user__email")
    readonly_fields = ("id", "created_at", "updated_at")
    autocomplete_fields = ("relationship", "granted_by", "revoked_by")


@admin.register(AthleteGoal)
class AthleteGoalAdmin(PreservedAdminMixin, admin.ModelAdmin):
    list_display = ("title", "athlete", "goal_type", "priority", "status", "starts_on", "ends_on", "source")
    list_filter = ("goal_type", "priority", "status", "source")
    search_fields = ("title", "athlete__user__email", "athlete__user__first_name")
    readonly_fields = ("id", "created_at", "updated_at")
    autocomplete_fields = ("athlete", "created_by", "updated_by")


@admin.register(AthleteContext)
class AthleteContextAdmin(PreservedAdminMixin, admin.ModelAdmin):
    list_display = ("athlete", "training_location", "target_sessions_per_week", "session_duration_minutes", "valid_from", "valid_to", "source")
    list_filter = ("training_location", "daily_activity_level", "source")
    search_fields = ("athlete__user__email", "athlete__user__first_name")
    readonly_fields = ("id", "created_at", "updated_at")
    autocomplete_fields = ("athlete", "created_by")
    inlines = (ContextAvailableDayInline, ContextEquipmentInline)


@admin.register(CoachObservation)
class CoachObservationAdmin(PreservedAdminMixin, admin.ModelAdmin):
    list_display = ("athlete", "category", "title", "author", "recorded_at")
    list_filter = ("category", "recorded_at")
    search_fields = ("title", "text", "athlete__user__email", "author__email")
    readonly_fields = ("id", "created_at", "updated_at")
    autocomplete_fields = ("athlete", "author")
