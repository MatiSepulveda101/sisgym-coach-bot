from django.contrib import admin

from accounts.admin import PreservedAdminMixin

from .models import DailyNutritionLog, Food, Meal, MealItem, NutritionGoal, PlannedMeal, PlannedMealItem


@admin.register(NutritionGoal)
class NutritionGoalAdmin(PreservedAdminMixin, admin.ModelAdmin):
    list_display = ("athlete", "valid_from", "valid_to", "calories_kcal", "protein_g", "carbohydrate_g", "fat_g", "created_by")
    list_filter = ("valid_from",)
    search_fields = ("athlete__user__email", "notes")
    readonly_fields = ("id", "created_at")


@admin.register(DailyNutritionLog)
class DailyNutritionLogAdmin(PreservedAdminMixin, admin.ModelAdmin):
    list_display = ("athlete", "date", "recording_mode", "calories_kcal", "protein_g", "carbohydrate_g", "fat_g", "water_ml", "source")
    list_filter = ("recording_mode", "source", "date")
    search_fields = ("athlete__user__email", "notes")
    readonly_fields = ("id", "created_at", "updated_at")


@admin.register(Food)
class FoodAdmin(PreservedAdminMixin, admin.ModelAdmin):
    list_display = ("name", "barcode", "brand", "reference_quantity", "reference_unit", "calories_kcal", "protein_g", "carbohydrate_g", "fat_g", "is_active")
    list_filter = ("reference_unit", "is_active")
    search_fields = ("name", "barcode", "brand")
    readonly_fields = ("id", "created_at")


@admin.register(PlannedMeal)
class PlannedMealAdmin(PreservedAdminMixin, admin.ModelAdmin):
    list_display = ("athlete", "title", "meal_type", "suggested_time", "position", "is_active", "created_by")
    list_filter = ("meal_type", "is_active")
    search_fields = ("athlete__user__email", "title", "notes")
    readonly_fields = ("id", "created_at")


@admin.register(PlannedMealItem)
class PlannedMealItemAdmin(PreservedAdminMixin, admin.ModelAdmin):
    list_display = ("planned_meal", "food", "quantity", "created_at")
    search_fields = ("planned_meal__title", "food__name")
    readonly_fields = ("id", "created_at")


@admin.register(Meal)
class MealAdmin(PreservedAdminMixin, admin.ModelAdmin):
    list_display = ("daily_log", "display_title", "meal_type", "eaten_at", "planned_meal", "created_by", "created_at")
    list_filter = ("meal_type",)
    search_fields = ("daily_log__athlete__user__email", "title", "notes")
    readonly_fields = ("id", "created_at")


@admin.register(MealItem)
class MealItemAdmin(PreservedAdminMixin, admin.ModelAdmin):
    list_display = ("meal", "snapshot_food_name", "quantity", "snapshot_calories_kcal", "snapshot_protein_g", "snapshot_carbohydrate_g", "snapshot_fat_g")
    search_fields = ("snapshot_food_name", "meal__daily_log__athlete__user__email")
    readonly_fields = ("id", "created_at")
