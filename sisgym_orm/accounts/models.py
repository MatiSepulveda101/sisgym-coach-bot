import hashlib
import secrets
import uuid

from django.contrib.auth.base_user import AbstractBaseUser
from django.contrib.auth.models import PermissionsMixin
from django.db import models
from django.db.models.functions import Lower, Trim
from django.utils import timezone

from .managers import UserManager
from .validators import validate_timezone


class User(AbstractBaseUser, PermissionsMixin):
    class RegistrationSource(models.TextChoices):
        ADMIN_CREATED = "admin_created", "Administración / Operador"
        SELF_EMAIL = "self_email", "Registro propio por correo"
        GOOGLE_OAUTH = "google_oauth", "Google OAuth"
        DEV_COMMAND = "dev_command", "Comando de desarrollo"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    email = models.EmailField("correo electrónico", unique=True)
    first_name = models.CharField("nombre", max_length=150, blank=True)
    last_name = models.CharField("apellidos", max_length=150, blank=True)
    is_active = models.BooleanField("activo", default=True)
    is_staff = models.BooleanField("acceso al administrador", default=False)
    timezone = models.CharField("zona horaria", max_length=64, default="America/Santiago", validators=[validate_timezone])
    registration_source = models.CharField(
        "origen del registro",
        max_length=24,
        choices=RegistrationSource.choices,
        default=RegistrationSource.ADMIN_CREATED,
    )
    google_sub = models.CharField("identificador de Google", max_length=255, null=True, blank=True, unique=True)
    email_verified_at = models.DateTimeField("correo verificado el", null=True, blank=True)
    created_at = models.DateTimeField("creado el", auto_now_add=True)
    updated_at = models.DateTimeField("actualizado el", auto_now=True)

    objects = UserManager()
    USERNAME_FIELD = "email"
    EMAIL_FIELD = "email"
    REQUIRED_FIELDS = []

    class Meta:
        verbose_name = "usuario"
        verbose_name_plural = "usuarios"
        ordering = ["email"]
        constraints = [
            models.UniqueConstraint(Lower("email"), name="accounts_user_email_ci_unique"),
            models.CheckConstraint(condition=models.Q(email=Lower(Trim("email"))) & ~models.Q(email=""), name="accounts_user_email_canonical"),
            models.CheckConstraint(
                condition=models.Q(registration_source__in=["admin_created", "self_email", "google_oauth", "dev_command"]),
                name="accounts_user_reg_source_valid",
            ),
            models.CheckConstraint(
                condition=models.Q(google_sub__isnull=True) | ~models.Q(google_sub=""),
                name="accounts_user_google_sub_not_blank",
            ),
        ]

    def clean(self):
        super().clean()
        self.email = type(self).objects.normalize_email(self.email)
        if self.google_sub is not None:
            self.google_sub = self.google_sub.strip() or None

    def save(self, *args, **kwargs):
        self.email = type(self).objects.normalize_email(self.email)
        if self.google_sub is not None:
            self.google_sub = self.google_sub.strip() or None
        validate_timezone(self.timezone)
        super().save(*args, **kwargs)

    def get_full_name(self):
        return f"{self.first_name} {self.last_name}".strip()

    def get_short_name(self):
        return self.first_name or self.email

    def __str__(self):
        return self.email


class CoachProfile(models.Model):
    user = models.OneToOneField(User, on_delete=models.PROTECT, primary_key=True, related_name="coach_profile", verbose_name="usuario")
    display_name = models.CharField("nombre público", max_length=150)
    bio = models.TextField("biografía (opcional)", blank=True)
    created_at = models.DateTimeField("creado el", auto_now_add=True)
    updated_at = models.DateTimeField("actualizado el", auto_now=True)

    class Meta:
        verbose_name = "perfil de entrenador"
        verbose_name_plural = "perfiles de entrenador"

    def __str__(self):
        return self.display_name


class AthleteProfile(models.Model):
    class ExperienceLevel(models.TextChoices):
        UNSPECIFIED = "unspecified", "Sin especificar"
        BEGINNER = "beginner", "Principiante"
        INTERMEDIATE = "intermediate", "Intermedio"
        ADVANCED = "advanced", "Avanzado"

    user = models.OneToOneField(User, on_delete=models.PROTECT, primary_key=True, related_name="athlete_profile", verbose_name="usuario")
    birth_date = models.DateField("fecha de nacimiento (opcional)", null=True, blank=True)
    training_started_on = models.DateField("inicio de entrenamiento (opcional)", null=True, blank=True)
    experience_level = models.CharField("experiencia", max_length=16, choices=ExperienceLevel.choices, default=ExperienceLevel.UNSPECIFIED)
    notes = models.TextField("notas (opcional)", blank=True)
    created_at = models.DateTimeField("creado el", auto_now_add=True)
    updated_at = models.DateTimeField("actualizado el", auto_now=True)

    class Meta:
        verbose_name = "perfil de atleta"
        verbose_name_plural = "perfiles de atleta"
        constraints = [models.CheckConstraint(condition=models.Q(experience_level__in=["unspecified", "beginner", "intermediate", "advanced"]), name="accounts_athlete_experience_valid")]

    def __str__(self):
        return self.user.get_full_name() or self.user.email


class ApiAccessToken(models.Model):
    """Token Bearer de solo lectura (almacenado como hash SHA-256) para conectar asistentes IA externos."""

    SCOPE_CHOICES = [
        ("consolidation", "Control semanal consolidado"),
        ("training", "Planes y rutinas"),
        ("workouts", "Historial y volumen muscular"),
        ("nutrition", "Nutrición diaria y comidas"),
        ("measurements", "Mediciones corporales"),
        ("wellness", "Bienestar, cardio y molestias"),
        ("athlete_write", "App móvil de atleta (registrar entrenos, comidas, mediciones y bienestar)"),
        ("coach_write", "Actuar como entrenador (crear planes, macros y revisiones)"),
    ]
    VALID_SCOPES = {code for code, _ in SCOPE_CHOICES}

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    user = models.ForeignKey(
        User,
        on_delete=models.CASCADE,
        related_name="api_access_tokens",
        verbose_name="usuario",
    )
    name = models.CharField("nombre descriptivo", max_length=100)
    token_prefix = models.CharField("prefijo visible", max_length=16)
    token_hash = models.CharField("hash SHA-256", max_length=64, unique=True)
    scopes = models.JSONField("permisos (scopes)", default=list)
    is_active = models.BooleanField("activo", default=True)
    expires_at = models.DateTimeField("expira el (opcional)", null=True, blank=True)
    last_used_at = models.DateTimeField("último uso", null=True, blank=True)
    revoked_at = models.DateTimeField("revocado el", null=True, blank=True)
    created_at = models.DateTimeField("creado el", auto_now_add=True)

    class Meta:
        verbose_name = "token de API"
        verbose_name_plural = "tokens de API"
        ordering = ["-created_at"]
        indexes = [
            models.Index(fields=["user", "is_active"], name="accounts_apitok_usr_act_idx"),
        ]

    @classmethod
    def hash_raw_token(cls, raw_token):
        return hashlib.sha256((raw_token or "").encode("utf-8")).hexdigest()

    @classmethod
    def issue_token(cls, *, user, name, scopes, expires_at=None):
        clean_scopes = [s for s in (scopes or []) if s in cls.VALID_SCOPES]
        if not clean_scopes:
            clean_scopes = sorted(cls.VALID_SCOPES)
        raw_token = f"sg_live_{secrets.token_urlsafe(32)}"
        obj = cls.objects.create(
            user=user,
            name=(name or "Asistente IA").strip()[:100],
            token_prefix=raw_token[:14],
            token_hash=cls.hash_raw_token(raw_token),
            scopes=clean_scopes,
            expires_at=expires_at,
        )
        return obj, raw_token

    @classmethod
    def authenticate_raw(cls, raw_token):
        if not raw_token or not raw_token.startswith("sg_live_"):
            return None
        digest = cls.hash_raw_token(raw_token)
        tok = (
            cls.objects.select_related("user")
            .filter(
                token_hash=digest,
                is_active=True,
                revoked_at__isnull=True,
                user__is_active=True,
            )
            .first()
        )
        if tok is None:
            return None
        if tok.expires_at is not None and tok.expires_at <= timezone.now():
            return None
        cls.objects.filter(pk=tok.pk).update(last_used_at=timezone.now())
        return tok

    def has_scope(self, scope):
        return scope in (self.scopes or [])

    def revoke(self):
        if self.revoked_at is None or self.is_active:
            self.is_active = False
            self.revoked_at = timezone.now()
            self.save(update_fields=["is_active", "revoked_at"])

    def __str__(self):
        return f"{self.name} ({self.token_prefix}…)"
