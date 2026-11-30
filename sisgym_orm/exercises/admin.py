from django.contrib import admin

from accounts.admin import PreservedAdminMixin

from .models import Equipment, Exercise, ExerciseEquipment, ExerciseSecondaryMuscle, MuscleGroup


class ExerciseSecondaryMuscleInline(admin.TabularInline):
    model = ExerciseSecondaryMuscle
    extra = 0


class ExerciseEquipmentInline(admin.TabularInline):
    model = ExerciseEquipment
    extra = 0


@admin.register(MuscleGroup)
class MuscleGroupAdmin(PreservedAdminMixin, admin.ModelAdmin):
    list_display = ("name", "code", "body_region", "is_active")
    list_filter = ("body_region", "is_active")
    search_fields = ("name", "code")
    readonly_fields = ("id", "created_at", "updated_at")


@admin.register(Equipment)
class EquipmentAdmin(PreservedAdminMixin, admin.ModelAdmin):
    list_display = ("name", "code", "category", "requires_external_load", "is_active")
    list_filter = ("category", "requires_external_load", "is_active")
    search_fields = ("name", "code")
    readonly_fields = ("id", "created_at", "updated_at")


@admin.register(Exercise)
class ExerciseAdmin(PreservedAdminMixin, admin.ModelAdmin):
    list_display = (
        "name",
        "primary_muscle_group",
        "tracking_type",
        "load_type",
        "visibility",
        "is_active",
        "created_by",
    )
    list_filter = ("visibility", "is_active", "tracking_type", "load_type", "movement_pattern")
    search_fields = ("name", "description", "coaching_cues")
    readonly_fields = ("id", "created_at", "updated_at")
    autocomplete_fields = ("primary_muscle_group", "parent_variant", "created_by")
    inlines = (ExerciseSecondaryMuscleInline, ExerciseEquipmentInline)
