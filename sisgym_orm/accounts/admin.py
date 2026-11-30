from django.contrib import admin
from django.contrib.auth.admin import UserAdmin as BaseUserAdmin
from .forms import AdminUserChangeForm, AdminUserCreationForm, AthleteInlineForm
from .models import AthleteProfile, CoachProfile, User


class PreservedAdminMixin:
    def has_delete_permission(self, request, obj=None):
        return False


class CoachInline(admin.StackedInline):
    model = CoachProfile
    extra = 0
    can_delete = False
    readonly_fields = ("created_at", "updated_at")


class AthleteInline(admin.StackedInline):
    model = AthleteProfile
    form = AthleteInlineForm
    extra = 1
    can_delete = False
    readonly_fields = ("created_at", "updated_at")


@admin.register(User)
class UserAdmin(PreservedAdminMixin, BaseUserAdmin):
    form = AdminUserChangeForm
    add_form = AdminUserCreationForm
    list_display = ("email", "first_name", "last_name", "is_active", "is_staff")
    list_filter = ("is_active", "is_staff", "is_superuser")
    ordering = ("email",)
    search_fields = ("email", "first_name", "last_name")
    readonly_fields = ("id", "registration_source", "google_sub", "email_verified_at", "last_login", "created_at", "updated_at")
    fieldsets = (
        (None, {"fields": ("email", "password")}),
        ("Datos personales", {"fields": ("first_name", "last_name", "timezone")}),
        ("Permisos administrativos", {"fields": ("is_active", "is_staff", "is_superuser", "groups", "user_permissions")}),
        ("Registro", {"fields": ("id", "registration_source", "google_sub", "email_verified_at", "last_login", "created_at", "updated_at")}),
    )
    add_fieldsets = ((None, {"classes": ("wide",), "fields": ("email", "first_name", "last_name", "timezone", "password1", "password2")}),)
    inlines = (CoachInline, AthleteInline)


@admin.register(CoachProfile)
class CoachProfileAdmin(PreservedAdminMixin, admin.ModelAdmin):
    list_display = ("display_name", "user", "created_at")
    search_fields = ("display_name", "user__email")
    readonly_fields = ("created_at", "updated_at")
    autocomplete_fields = ("user",)


@admin.register(AthleteProfile)
class AthleteProfileAdmin(PreservedAdminMixin, admin.ModelAdmin):
    list_display = ("user", "experience_level", "created_at")
    search_fields = ("user__email", "user__first_name", "user__last_name")
    readonly_fields = ("created_at", "updated_at")
    autocomplete_fields = ("user",)


admin.site.site_header = "Administración de SisGym"
admin.site.site_title = "SisGym"
admin.site.index_title = "Cuentas y perfiles"
