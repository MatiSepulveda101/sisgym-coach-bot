import uuid

from django.db import models
from django.utils import timezone


class CoachingRelationship(models.Model):
    """Vínculo histórico y vigente entre un perfil de entrenador y un perfil de atleta."""

    class Status(models.TextChoices):
        PENDING = "pending", "Pendiente"
        ACTIVE = "active", "Activo"
        ENDED = "ended", "Finalizado"
        REJECTED = "rejected", "Rechazado"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    coach = models.ForeignKey(
        "accounts.CoachProfile",
        on_delete=models.PROTECT,
        related_name="coaching_relationships",
        verbose_name="entrenador",
    )
    athlete = models.ForeignKey(
        "accounts.AthleteProfile",
        on_delete=models.PROTECT,
        related_name="coaching_relationships",
        verbose_name="atleta",
    )
    status = models.CharField(
        "estado",
        max_length=16,
        choices=Status.choices,
        default=Status.PENDING,
    )
    invited_by = models.ForeignKey(
        "accounts.User",
        on_delete=models.PROTECT,
        related_name="sent_coaching_invitations",
        verbose_name="invitado por",
    )
    invited_at = models.DateTimeField("fecha de invitación", default=timezone.now)
    invitation_note = models.TextField("mensaje de invitación (opcional)", blank=True)
    responded_by = models.ForeignKey(
        "accounts.User",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="responded_coaching_invitations",
        verbose_name="respondido por",
    )
    accepted_at = models.DateTimeField("fecha de aceptación", null=True, blank=True)
    rejected_at = models.DateTimeField("fecha de rechazo", null=True, blank=True)
    ended_by = models.ForeignKey(
        "accounts.User",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="ended_coaching_relationships",
        verbose_name="finalizado por",
    )
    ended_at = models.DateTimeField("fecha de término", null=True, blank=True)
    status_reason = models.TextField("motivo de rechazo o término (opcional)", blank=True)
    created_at = models.DateTimeField("creado el", auto_now_add=True)
    updated_at = models.DateTimeField("actualizado el", auto_now=True)

    class Meta:
        verbose_name = "vínculo entrenador-atleta"
        verbose_name_plural = "vínculos entrenador-atleta"
        ordering = ["-invited_at", "-created_at"]
        indexes = [
            models.Index(fields=["coach", "status"], name="coaching_rel_coach_status_idx"),
            models.Index(fields=["athlete", "status"], name="coaching_rel_athlete_stat_idx"),
        ]
        constraints = [
            models.CheckConstraint(
                condition=~models.Q(coach_id=models.F("athlete_id")),
                name="coaching_rel_no_self_link",
            ),
            models.CheckConstraint(
                condition=models.Q(status__in=["pending", "active", "ended", "rejected"]),
                name="coaching_rel_status_valid",
            ),
            models.CheckConstraint(
                condition=models.Q(invited_by_id=models.F("coach_id")),
                name="coaching_rel_inviter_is_coach",
            ),
            models.CheckConstraint(
                condition=models.Q(responded_by__isnull=True) | models.Q(responded_by_id=models.F("athlete_id")),
                name="coaching_rel_responder_is_athlete",
            ),
            models.CheckConstraint(
                condition=models.Q(ended_by__isnull=True)
                | models.Q(ended_by_id=models.F("coach_id"))
                | models.Q(ended_by_id=models.F("athlete_id")),
                name="coaching_rel_ender_in_pair",
            ),
            models.CheckConstraint(
                condition=(
                    models.Q(
                        status="pending",
                        accepted_at__isnull=True,
                        rejected_at__isnull=True,
                        ended_at__isnull=True,
                        responded_by__isnull=True,
                        ended_by__isnull=True,
                    )
                    | models.Q(
                        status="active",
                        accepted_at__isnull=False,
                        rejected_at__isnull=True,
                        ended_at__isnull=True,
                        ended_by__isnull=True,
                    )
                    | models.Q(
                        status="rejected",
                        rejected_at__isnull=False,
                        accepted_at__isnull=True,
                        ended_at__isnull=True,
                        ended_by__isnull=True,
                    )
                    | models.Q(
                        status="ended",
                        ended_at__isnull=False,
                        rejected_at__isnull=True,
                    )
                ),
                name="coaching_rel_status_timestamps_valid",
            ),
            models.CheckConstraint(
                condition=(
                    (models.Q(accepted_at__isnull=True) | models.Q(accepted_at__gte=models.F("invited_at")))
                    & (models.Q(rejected_at__isnull=True) | models.Q(rejected_at__gte=models.F("invited_at")))
                    & (models.Q(ended_at__isnull=True) | models.Q(ended_at__gte=models.F("invited_at")))
                    & (
                        models.Q(ended_at__isnull=True)
                        | models.Q(accepted_at__isnull=True)
                        | models.Q(ended_at__gte=models.F("accepted_at"))
                    )
                ),
                name="coaching_rel_temporal_order_valid",
            ),
            models.UniqueConstraint(
                fields=["coach", "athlete"],
                condition=models.Q(status__in=["pending", "active"]),
                name="coaching_rel_open_pair_unique",
            ),
        ]

    @property
    def expected_invitee_id(self):
        return self.athlete_id

    @property
    def invitee_user(self):
        return self.athlete.user

    @property
    def inviter_role_label(self):
        return "Entrenador"

    def can_be_accepted_by(self, user):
        return bool(
            user
            and getattr(user, "is_authenticated", False)
            and self.status == self.Status.PENDING
            and user.pk == self.expected_invitee_id
        )

    def can_be_ended_by(self, user):
        if not user or not getattr(user, "is_authenticated", False):
            return False
        if self.status == self.Status.ACTIVE:
            return user.pk in (self.coach_id, self.athlete_id)
        if self.status == self.Status.PENDING:
            return user.pk == self.invited_by_id
        return False

    def __str__(self):
        return f"{self.coach} ↔ {self.athlete} ({self.get_status_display()})"


class DataAccessGrant(models.Model):
    """Permiso granular otorgado por el atleta a un entrenador dentro de un vínculo."""

    class Category(models.TextChoices):
        TRAINING = "training", "Entrenamiento y planificación"
        MEASUREMENTS = "measurements", "Mediciones corporales"
        NUTRITION = "nutrition", "Nutrición"
        WELLNESS = "wellness", "Bienestar y recuperación"
        PHOTOS = "photos", "Fotografías de progreso"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    relationship = models.ForeignKey(
        CoachingRelationship,
        on_delete=models.PROTECT,
        related_name="access_grants",
        verbose_name="vínculo",
    )
    category = models.CharField("categoría", max_length=24, choices=Category.choices)
    can_view = models.BooleanField("puede ver", default=True)
    can_edit = models.BooleanField("puede editar", default=False)
    granted_by = models.ForeignKey(
        "accounts.User",
        on_delete=models.PROTECT,
        related_name="granted_data_access_grants",
        verbose_name="otorgado por",
    )
    granted_at = models.DateTimeField("otorgado el", default=timezone.now)
    revoked_by = models.ForeignKey(
        "accounts.User",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="revoked_data_access_grants",
        verbose_name="revocado por",
    )
    revoked_at = models.DateTimeField("revocado el", null=True, blank=True)
    revocation_reason = models.CharField("motivo de revocación (opcional)", max_length=255, blank=True)
    created_at = models.DateTimeField("creado el", auto_now_add=True)
    updated_at = models.DateTimeField("actualizado el", auto_now=True)

    class Meta:
        verbose_name = "permiso de acceso por categoría"
        verbose_name_plural = "permisos de acceso por categoría"
        ordering = ["-granted_at", "-created_at"]
        indexes = [
            models.Index(fields=["relationship", "category"], name="coaching_grant_rel_cat_idx"),
        ]
        constraints = [
            models.CheckConstraint(
                condition=models.Q(category__in=["training", "measurements", "nutrition", "wellness", "photos"]),
                name="coaching_grant_category_valid",
            ),
            models.CheckConstraint(
                condition=models.Q(can_edit=False) | models.Q(can_view=True),
                name="coaching_grant_edit_implies_view",
            ),
            models.CheckConstraint(
                condition=models.Q(revoked_at__isnull=True, revoked_by__isnull=True)
                | models.Q(revoked_at__isnull=False),
                name="coaching_grant_revocation_state_valid",
            ),
            models.CheckConstraint(
                condition=models.Q(revoked_at__isnull=True) | models.Q(revoked_at__gte=models.F("granted_at")),
                name="coaching_grant_revoked_after_granted",
            ),
            models.UniqueConstraint(
                fields=["relationship", "category"],
                condition=models.Q(revoked_at__isnull=True),
                name="coaching_grant_active_category_unique",
            ),
        ]

    def save(self, *args, **kwargs):
        if self.granted_by_id is None and self.relationship_id is not None:
            self.granted_by_id = self.relationship.athlete_id
        super().save(*args, **kwargs)

    @property
    def is_active_grant(self):
        return self.revoked_at is None and self.can_view

    @property
    def is_effective(self):
        return (
            self.is_active_grant
            and self.relationship.status == CoachingRelationship.Status.ACTIVE
            and self.relationship.ended_at is None
        )

    @property
    def access_level_label(self):
        if not self.can_view:
            return "Sin acceso"
        return "Lectura y edición" if self.can_edit else "Solo lectura"

    def __str__(self):
        state = "vigente" if self.revoked_at is None else "revocado"
        return f"{self.relationship} · {self.get_category_display()} ({self.access_level_label}, {state})"


class RecordSource(models.TextChoices):
    ATHLETE_MANUAL = "athlete_manual", "Registro del atleta"
    COACH_MANUAL = "coach_manual", "Registro del entrenador"


class AthleteGoal(models.Model):
    """Objetivo deportivo estructurado del atleta con vigencia e historial."""

    class GoalType(models.TextChoices):
        STRENGTH = "strength", "Fuerza máxima"
        HYPERTROPHY = "hypertrophy", "Hipertrofia / Masa muscular"
        FAT_LOSS = "fat_loss", "Composición corporal / Definición"
        ENDURANCE = "endurance", "Resistencia / Acondicionamiento"
        MOBILITY = "mobility", "Movilidad y salud articular"
        SPORT_PERFORMANCE = "sport_performance", "Rendimiento deportivo"
        HABIT = "habit", "Adherencia y hábitos"
        OTHER = "other", "Otro objetivo"

    class Priority(models.TextChoices):
        PRIMARY = "primary", "Principal"
        SECONDARY = "secondary", "Secundario"
        MAINTENANCE = "maintenance", "Mantenimiento"

    class Status(models.TextChoices):
        ACTIVE = "active", "Activo"
        ACHIEVED = "achieved", "Logrado"
        PAUSED = "paused", "Pausado"
        CANCELLED = "cancelled", "Cancelado"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    athlete = models.ForeignKey(
        "accounts.AthleteProfile",
        on_delete=models.PROTECT,
        related_name="goals",
        verbose_name="atleta",
    )
    goal_type = models.CharField("tipo de objetivo", max_length=24, choices=GoalType.choices)
    priority = models.CharField("prioridad", max_length=16, choices=Priority.choices, default=Priority.PRIMARY)
    title = models.CharField("título del objetivo", max_length=150)
    description = models.TextField("detalle o contexto (opcional)", blank=True)
    target_metric = models.CharField("meta medible (opcional)", max_length=150, blank=True)
    starts_on = models.DateField("fecha de inicio", default=timezone.localdate)
    ends_on = models.DateField("fecha objetivo o fin (opcional)", null=True, blank=True)
    status = models.CharField("estado", max_length=16, choices=Status.choices, default=Status.ACTIVE)
    source = models.CharField("origen", max_length=24, choices=RecordSource.choices, default=RecordSource.ATHLETE_MANUAL)
    created_by = models.ForeignKey(
        "accounts.User",
        on_delete=models.PROTECT,
        related_name="created_athlete_goals",
        verbose_name="creado por",
    )
    updated_by = models.ForeignKey(
        "accounts.User",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="updated_athlete_goals",
        verbose_name="actualizado por",
    )
    status_reason = models.TextField("motivo de cambio de estado (opcional)", blank=True)
    created_at = models.DateTimeField("creado el", auto_now_add=True)
    updated_at = models.DateTimeField("actualizado el", auto_now=True)

    class Meta:
        verbose_name = "objetivo del atleta"
        verbose_name_plural = "objetivos del atleta"
        ordering = ["-starts_on", "-created_at"]
        indexes = [
            models.Index(fields=["athlete", "status", "starts_on"], name="coaching_goal_ath_stat_idx"),
        ]
        constraints = [
            models.CheckConstraint(
                condition=models.Q(ends_on__isnull=True) | models.Q(ends_on__gte=models.F("starts_on")),
                name="coaching_goal_dates_ordered",
            ),
            models.CheckConstraint(
                condition=models.Q(
                    goal_type__in=[
                        "strength",
                        "hypertrophy",
                        "fat_loss",
                        "endurance",
                        "mobility",
                        "sport_performance",
                        "habit",
                        "other",
                    ]
                ),
                name="coaching_goal_type_valid",
            ),
            models.CheckConstraint(
                condition=models.Q(priority__in=["primary", "secondary", "maintenance"]),
                name="coaching_goal_priority_valid",
            ),
            models.CheckConstraint(
                condition=models.Q(status__in=["active", "achieved", "paused", "cancelled"]),
                name="coaching_goal_status_valid",
            ),
            models.CheckConstraint(
                condition=models.Q(source__in=["athlete_manual", "coach_manual"]),
                name="coaching_goal_source_valid",
            ),
        ]

    def __str__(self):
        return f"{self.athlete} · {self.title} ({self.get_status_display()})"


class AthleteContext(models.Model):
    """Contexto versionado de disponibilidad, lugar, limitaciones y equipamiento del atleta."""

    class TrainingLocation(models.TextChoices):
        COMMERCIAL_GYM = "commercial_gym", "Gimnasio comercial"
        HOME_GYM = "home_gym", "Gimnasio en casa"
        OUTDOOR = "outdoor", "Aire libre / Parque"
        HYBRID = "hybrid", "Mixto (gimnasio y casa)"
        OTHER = "other", "Otro"

    class DailyActivityLevel(models.TextChoices):
        SEDENTARY = "sedentary", "Sedentario (trabajo sentado)"
        LIGHTLY_ACTIVE = "lightly_active", "Actividad ligera"
        MODERATELY_ACTIVE = "moderately_active", "Moderadamente activo"
        VERY_ACTIVE = "very_active", "Muy activo / Trabajo físico"

    class PreferredTime(models.TextChoices):
        MORNING = "morning", "Mañana"
        MIDDAY = "midday", "Mediodía"
        AFTERNOON = "afternoon", "Tarde"
        EVENING = "evening", "Noche"
        FLEXIBLE = "flexible", "Horario flexible"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    athlete = models.ForeignKey(
        "accounts.AthleteProfile",
        on_delete=models.PROTECT,
        related_name="contexts",
        verbose_name="atleta",
    )
    training_location = models.CharField(
        "lugar habitual de entrenamiento",
        max_length=24,
        choices=TrainingLocation.choices,
        default=TrainingLocation.COMMERCIAL_GYM,
    )
    target_sessions_per_week = models.PositiveSmallIntegerField(
        "sesiones objetivo por semana (opcional)",
        null=True,
        blank=True,
    )
    session_duration_minutes = models.PositiveSmallIntegerField(
        "duración habitual por sesión en minutos (opcional)",
        null=True,
        blank=True,
    )
    preferred_time_of_day = models.CharField(
        "horario preferido",
        max_length=16,
        choices=PreferredTime.choices,
        default=PreferredTime.FLEXIBLE,
    )
    daily_activity_level = models.CharField(
        "nivel de actividad diaria fuera del entrenamiento",
        max_length=24,
        choices=DailyActivityLevel.choices,
        default=DailyActivityLevel.MODERATELY_ACTIVE,
    )
    preferences = models.TextField("preferencias de entrenamiento (opcional)", blank=True)
    declared_limitations = models.TextField("limitaciones o molestias declaradas (opcional)", blank=True)
    cardio_availability_notes = models.TextField("disponibilidad o preferencias de cardio (opcional)", blank=True)
    available_equipment = models.ManyToManyField(
        "exercises.Equipment",
        through="ContextEquipment",
        related_name="athlete_contexts",
        blank=True,
        verbose_name="equipamiento disponible",
    )
    valid_from = models.DateField("vigente desde", default=timezone.localdate)
    valid_to = models.DateField("vigente hasta (opcional)", null=True, blank=True)
    source = models.CharField("origen", max_length=24, choices=RecordSource.choices, default=RecordSource.ATHLETE_MANUAL)
    created_by = models.ForeignKey(
        "accounts.User",
        on_delete=models.PROTECT,
        related_name="created_athlete_contexts",
        verbose_name="registrado por",
    )
    created_at = models.DateTimeField("creado el", auto_now_add=True)
    updated_at = models.DateTimeField("actualizado el", auto_now=True)

    class Meta:
        verbose_name = "contexto del atleta"
        verbose_name_plural = "contextos del atleta"
        ordering = ["-valid_from", "-created_at"]
        indexes = [
            models.Index(fields=["athlete", "valid_from"], name="coaching_ctx_ath_from_idx"),
        ]
        constraints = [
            models.CheckConstraint(
                condition=models.Q(session_duration_minutes__isnull=True) | models.Q(session_duration_minutes__gt=0),
                name="coaching_ctx_duration_pos",
            ),
            models.CheckConstraint(
                condition=models.Q(target_sessions_per_week__isnull=True)
                | (models.Q(target_sessions_per_week__gte=1) & models.Q(target_sessions_per_week__lte=14)),
                name="coaching_ctx_sessions_range",
            ),
            models.CheckConstraint(
                condition=models.Q(valid_to__isnull=True) | models.Q(valid_to__gte=models.F("valid_from")),
                name="coaching_ctx_dates_ordered",
            ),
            models.CheckConstraint(
                condition=models.Q(
                    training_location__in=["commercial_gym", "home_gym", "outdoor", "hybrid", "other"]
                ),
                name="coaching_ctx_location_valid",
            ),
            models.CheckConstraint(
                condition=models.Q(
                    daily_activity_level__in=["sedentary", "lightly_active", "moderately_active", "very_active"]
                ),
                name="coaching_ctx_activity_valid",
            ),
            models.CheckConstraint(
                condition=models.Q(preferred_time_of_day__in=["morning", "midday", "afternoon", "evening", "flexible"]),
                name="coaching_ctx_time_valid",
            ),
            models.CheckConstraint(
                condition=models.Q(source__in=["athlete_manual", "coach_manual"]),
                name="coaching_ctx_source_valid",
            ),
        ]

    @property
    def is_current(self):
        return self.valid_to is None

    def __str__(self):
        return f"{self.athlete} · contexto desde {self.valid_from}"


class ContextAvailableDay(models.Model):
    """Día de la semana disponible dentro de un contexto de entrenamiento."""

    class Weekday(models.IntegerChoices):
        MONDAY = 1, "Lunes"
        TUESDAY = 2, "Martes"
        WEDNESDAY = 3, "Miércoles"
        THURSDAY = 4, "Jueves"
        FRIDAY = 5, "Viernes"
        SATURDAY = 6, "Sábado"
        SUNDAY = 7, "Domingo"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    context = models.ForeignKey(
        AthleteContext,
        on_delete=models.PROTECT,
        related_name="available_days",
        verbose_name="contexto",
    )
    weekday = models.PositiveSmallIntegerField("día de la semana", choices=Weekday.choices)
    max_duration_minutes = models.PositiveSmallIntegerField("minutos máximos ese día (opcional)", null=True, blank=True)
    notes = models.CharField("nota de horario (opcional)", max_length=150, blank=True)

    class Meta:
        verbose_name = "día disponible del contexto"
        verbose_name_plural = "días disponibles del contexto"
        ordering = ["weekday"]
        constraints = [
            models.UniqueConstraint(fields=["context", "weekday"], name="coaching_ctx_day_unique"),
            models.CheckConstraint(
                condition=models.Q(weekday__gte=1) & models.Q(weekday__lte=7),
                name="coaching_ctx_day_weekday_valid",
            ),
            models.CheckConstraint(
                condition=models.Q(max_duration_minutes__isnull=True) | models.Q(max_duration_minutes__gt=0),
                name="coaching_ctx_day_duration_pos",
            ),
        ]

    def __str__(self):
        return f"{self.context} · {self.get_weekday_display()}"


class ContextEquipment(models.Model):
    """Equipamiento al que tiene acceso el atleta dentro de un contexto vigente."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    context = models.ForeignKey(
        AthleteContext,
        on_delete=models.PROTECT,
        related_name="equipment_items",
        verbose_name="contexto",
    )
    equipment = models.ForeignKey(
        "exercises.Equipment",
        on_delete=models.PROTECT,
        related_name="context_items",
        verbose_name="equipamiento",
    )
    max_weight_kg = models.DecimalField(
        "carga máxima disponible en kg (opcional)",
        max_digits=12,
        decimal_places=3,
        null=True,
        blank=True,
    )
    notes = models.CharField("detalle (opcional)", max_length=150, blank=True)

    class Meta:
        verbose_name = "equipamiento disponible en contexto"
        verbose_name_plural = "equipamientos disponibles en contexto"
        ordering = ["equipment__name"]
        constraints = [
            models.UniqueConstraint(fields=["context", "equipment"], name="coaching_ctx_eq_unique"),
            models.CheckConstraint(
                condition=models.Q(max_weight_kg__isnull=True) | models.Q(max_weight_kg__gt=0),
                name="coaching_ctx_eq_weight_pos",
            ),
        ]

    def __str__(self):
        return f"{self.context} · {self.equipment}"


class CoachObservation(models.Model):
    """Observación cualitativa registrada por el entrenador, acotada por categoría y autorización vigente."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    athlete = models.ForeignKey(
        "accounts.AthleteProfile",
        on_delete=models.PROTECT,
        related_name="coach_observations",
        verbose_name="atleta",
    )
    author = models.ForeignKey(
        "accounts.User",
        on_delete=models.PROTECT,
        related_name="authored_observations",
        verbose_name="autor",
    )
    category = models.CharField(
        "categoría",
        max_length=20,
        choices=DataAccessGrant.Category.choices,
        default=DataAccessGrant.Category.TRAINING,
    )
    recorded_at = models.DateTimeField("fecha de observación", default=timezone.now)
    title = models.CharField("título breve", max_length=160)
    text = models.TextField("observación detallada")
    created_at = models.DateTimeField("creado el", auto_now_add=True)
    updated_at = models.DateTimeField("actualizado el", auto_now=True)

    class Meta:
        verbose_name = "observación del entrenador"
        verbose_name_plural = "observaciones del entrenador"
        ordering = ["-recorded_at", "-created_at"]
        indexes = [
            models.Index(fields=["athlete", "-recorded_at"], name="coaching_obs_ath_rec_idx"),
        ]
        constraints = [
            models.CheckConstraint(
                condition=models.Q(category__in=["training", "measurements", "nutrition", "wellness", "photos"]),
                name="coaching_obs_cat_valid",
            ),
        ]

    def __str__(self):
        return f"{self.athlete} · [{self.get_category_display()}] {self.title}"


class WeeklyCoachReview(models.Model):
    """Decisión y ajuste semanal guardado por el entrenador tras revisar el Control Semanal."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    athlete = models.ForeignKey(
        "accounts.AthleteProfile",
        on_delete=models.PROTECT,
        related_name="weekly_coach_reviews",
        verbose_name="atleta",
    )
    author = models.ForeignKey(
        "accounts.User",
        on_delete=models.PROTECT,
        related_name="authored_weekly_reviews",
        verbose_name="autor",
    )
    week_start = models.DateField("lunes de la semana")
    decision_notes = models.TextField("decisión / ajuste para la semana")
    calorie_adjustment_kcal = models.IntegerField("ajuste calórico kcal (opcional)", null=True, blank=True)
    cardio_target_minutes = models.PositiveSmallIntegerField("meta semanal de cardio min (opcional)", null=True, blank=True)
    created_at = models.DateTimeField("creado el", auto_now_add=True)
    updated_at = models.DateTimeField("actualizado el", auto_now=True)

    class Meta:
        verbose_name = "revisión semanal del entrenador"
        verbose_name_plural = "revisiones semanales del entrenador"
        ordering = ["-week_start", "-updated_at"]
        constraints = [
            models.UniqueConstraint(fields=["athlete", "week_start"], name="coaching_weekly_rev_ath_wk_uniq"),
        ]

    def __str__(self):
        return f"{self.athlete} · Sem {self.week_start:%d/%m/%Y}"
