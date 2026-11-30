from django.contrib import admin

from accounts.admin import PreservedAdminMixin

from .models import DailyCheckIn, DiscomfortReport


@admin.register(DailyCheckIn)
class DailyCheckInAdmin(PreservedAdminMixin, admin.ModelAdmin):
    list_display = ("athlete", "date", "sleep_hours", "sleep_quality", "energy_level", "stress_level", "motivation_level", "source")
    list_filter = ("source", "date")
    search_fields = ("athlete__user__email", "notes")
    readonly_fields = ("id", "created_at", "updated_at")


@admin.register(DiscomfortReport)
class DiscomfortReportAdmin(PreservedAdminMixin, admin.ModelAdmin):
    list_display = ("athlete", "reported_at", "body_area", "side", "intensity", "workout_session", "source")
    list_filter = ("body_area", "side", "source")
    search_fields = ("athlete__user__email", "description")
    readonly_fields = ("id", "created_at")
