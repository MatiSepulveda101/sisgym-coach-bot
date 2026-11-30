from django.contrib import admin

from accounts.admin import PreservedAdminMixin

from .models import BodyAssessment, MeasurementReading, MeasurementType, ProgressPhoto


class MeasurementReadingInline(admin.TabularInline):
    model = MeasurementReading
    extra = 0
    can_delete = False
    readonly_fields = ("id", "measurement_type", "value", "unit", "side", "repetition_index", "notes", "created_at")

    def has_add_permission(self, request, obj=None):
        return False

    def has_change_permission(self, request, obj=None):
        return False


@admin.register(MeasurementType)
class MeasurementTypeAdmin(PreservedAdminMixin, admin.ModelAdmin):
    list_display = ("code", "name", "category", "canonical_unit", "supports_side", "display_order", "is_active")
    list_filter = ("category", "canonical_unit", "supports_side", "is_active")
    search_fields = ("code", "name")
    readonly_fields = ("id", "created_at", "updated_at")


@admin.register(BodyAssessment)
class BodyAssessmentAdmin(PreservedAdminMixin, admin.ModelAdmin):
    list_display = ("athlete", "measured_at", "protocol", "instrument", "source", "recorded_by")
    list_filter = ("source",)
    search_fields = ("athlete__user__email", "protocol", "instrument")
    readonly_fields = ("id", "created_at", "updated_at")
    inlines = [MeasurementReadingInline]


@admin.register(MeasurementReading)
class MeasurementReadingAdmin(PreservedAdminMixin, admin.ModelAdmin):
    list_display = ("assessment", "measurement_type", "side", "repetition_index", "value", "unit", "created_at")
    list_filter = ("unit", "side", "measurement_type")
    search_fields = ("assessment__athlete__user__email", "measurement_type__name")
    readonly_fields = ("id", "assessment", "measurement_type", "value", "unit", "side", "repetition_index", "created_at")


@admin.register(ProgressPhoto)
class ProgressPhotoAdmin(PreservedAdminMixin, admin.ModelAdmin):
    list_display = ("athlete", "view", "taken_at", "content_type", "file_size_bytes", "uploaded_by")
    list_filter = ("view", "content_type")
    search_fields = ("athlete__user__email", "notes")
    readonly_fields = ("id", "relative_path", "content_type", "file_size_bytes", "created_at")
