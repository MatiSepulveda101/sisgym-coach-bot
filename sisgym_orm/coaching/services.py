from datetime import timedelta

from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.db.models import Avg, Q
from django.utils import timezone

from accounts.models import AthleteProfile, CoachProfile, User
from exercises.models import Equipment

from .models import (
    AthleteContext,
    AthleteGoal,
    CoachObservation,
    CoachingRelationship,
    ContextAvailableDay,
    ContextEquipment,
    DataAccessGrant,
    RecordSource,
)

ACCESS_LEVEL_MAP = {
    "none": (False, False),
    "view": (True, False),
    "edit": (True, True),
}

ACCESS_LEVEL_LABELS = {
    "none": "Sin acceso",
    "view": "Solo lectura",
    "edit": "Lectura y edición",
}


def _assert_active_user(user):
    if not user or not getattr(user, "is_authenticated", False):
        raise PermissionDenied("Debes iniciar sesión para realizar esta acción.")
    if not User.objects.filter(pk=user.pk, is_active=True).exists():
        raise PermissionDenied("Tu cuenta no está activa.")


def _resolve_profiles_for_invitation(*, actor, coach_profile, athlete_profile, target_email, initiator_role):
    if initiator_role is not None and initiator_role != "coach":
        raise PermissionDenied("Solo un entrenador puede enviar invitaciones de vinculación.")

    if coach_profile is not None and athlete_profile is not None:
        if actor.pk != coach_profile.pk:
            raise PermissionDenied("Solo el entrenador puede enviar invitaciones de vinculación.")
        return coach_profile, athlete_profile

    if not target_email:
        raise ValidationError("Debes ingresar el correo electrónico del atleta.")

    normalized_email = User.objects.normalize_email(target_email)
    if not normalized_email:
        raise ValidationError("Ingresa un correo electrónico válido.")

    coach_profile = CoachProfile.objects.select_related("user").filter(pk=actor.pk, user__is_active=True).first()
    if coach_profile is None:
        raise PermissionDenied("Solo una cuenta con perfil de entrenador activo puede invitar atletas.")

    target_user = User.objects.filter(email=normalized_email, is_active=True).first()
    if target_user is not None and target_user.pk == actor.pk:
        raise ValidationError("No puedes crear un vínculo contigo mismo.")

    athlete_profile = (
        AthleteProfile.objects.select_related("user")
        .filter(user=target_user, user__is_active=True)
        .first()
        if target_user is not None
        else None
    )
    if athlete_profile is None:
        raise ValidationError("No encontramos una cuenta de atleta activa con ese correo electrónico.")
    return coach_profile, athlete_profile


def create_relationship_invitation(
    *,
    actor,
    coach_profile=None,
    athlete_profile=None,
    target_email=None,
    initiator_role=None,
    invitation_note="",
):
    """Crea una invitación pendiente enviada exclusivamente por el entrenador hacia un atleta."""
    _assert_active_user(actor)
    coach_profile, athlete_profile = _resolve_profiles_for_invitation(
        actor=actor,
        coach_profile=coach_profile,
        athlete_profile=athlete_profile,
        target_email=target_email,
        initiator_role=initiator_role,
    )

    if coach_profile.pk == athlete_profile.pk:
        raise ValidationError("No puedes crear un vínculo contigo mismo.")
    if actor.pk != coach_profile.pk:
        raise PermissionDenied("Solo el entrenador puede iniciar la invitación.")

    participant_ids = sorted([coach_profile.pk, athlete_profile.pk])
    with transaction.atomic():
        list(User.objects.select_for_update().filter(pk__in=participant_ids).order_by("pk"))

        locked_coach = CoachProfile.objects.select_related("user").filter(pk=coach_profile.pk, user__is_active=True).first()
        locked_athlete = AthleteProfile.objects.select_related("user").filter(pk=athlete_profile.pk, user__is_active=True).first()
        if locked_coach is None or locked_athlete is None:
            raise ValidationError("Ambas cuentas deben estar activas y contar con su perfil correspondiente.")

        open_exists = CoachingRelationship.objects.filter(
            coach=locked_coach,
            athlete=locked_athlete,
            status__in=[CoachingRelationship.Status.PENDING, CoachingRelationship.Status.ACTIVE],
        ).exists()
        if open_exists:
            raise ValidationError("Ya existe un vínculo pendiente o activo con este atleta.")

        return CoachingRelationship.objects.create(
            coach=locked_coach,
            athlete=locked_athlete,
            status=CoachingRelationship.Status.PENDING,
            invited_by=actor,
            invited_at=timezone.now(),
            invitation_note=(invitation_note or "").strip(),
        )


def accept_relationship(*, relationship_id, actor):
    """Acepta una invitación pendiente; solo puede hacerlo el atleta invitado y sin permisos automáticos."""
    _assert_active_user(actor)
    with transaction.atomic():
        relationship = (
            CoachingRelationship.objects.select_for_update()
            .select_related("coach__user", "athlete__user")
            .get(pk=relationship_id)
        )
        _assert_active_user(actor)
        if actor.pk != relationship.expected_invitee_id:
            raise PermissionDenied("Solo el atleta invitado puede aceptar la vinculación.")
        if relationship.status != CoachingRelationship.Status.PENDING:
            raise ValidationError("Solo se pueden aceptar invitaciones pendientes.")
        if not (relationship.coach.user.is_active and relationship.athlete.user.is_active):
            raise ValidationError("No es posible aceptar la invitación porque una de las cuentas no está activa.")

        relationship.status = CoachingRelationship.Status.ACTIVE
        relationship.accepted_at = max(timezone.now(), relationship.invited_at)
        relationship.responded_by = actor
        relationship.save(update_fields=["status", "accepted_at", "responded_by", "updated_at"])
        return relationship


def reject_relationship(*, relationship_id, actor, reason=""):
    """Rechaza una invitación pendiente conservando el registro histórico."""
    _assert_active_user(actor)
    with transaction.atomic():
        relationship = (
            CoachingRelationship.objects.select_for_update()
            .select_related("coach__user", "athlete__user")
            .get(pk=relationship_id)
        )
        _assert_active_user(actor)
        if actor.pk != relationship.expected_invitee_id:
            raise PermissionDenied("Solo el atleta invitado puede rechazar la vinculación.")
        if relationship.status != CoachingRelationship.Status.PENDING:
            raise ValidationError("Solo se pueden rechazar invitaciones pendientes.")

        relationship.status = CoachingRelationship.Status.REJECTED
        relationship.rejected_at = max(timezone.now(), relationship.invited_at)
        relationship.responded_by = actor
        relationship.status_reason = (reason or "").strip()
        relationship.save(update_fields=["status", "rejected_at", "responded_by", "status_reason", "updated_at"])
        return relationship


def end_relationship(*, relationship_id, actor, reason=""):
    """Finaliza un vínculo activo (o cancela una invitación enviada por el entrenador) y revoca permisos."""
    _assert_active_user(actor)
    with transaction.atomic():
        relationship = (
            CoachingRelationship.objects.select_for_update()
            .select_related("coach__user", "athlete__user")
            .get(pk=relationship_id)
        )
        _assert_active_user(actor)
        if actor.pk not in (relationship.coach_id, relationship.athlete_id):
            raise PermissionDenied("No participas en este vínculo.")

        if relationship.status == CoachingRelationship.Status.PENDING:
            if actor.pk != relationship.invited_by_id:
                raise PermissionDenied("Solo quien envió la invitación puede cancelarla; usa rechazar si fuiste invitado.")
        elif relationship.status != CoachingRelationship.Status.ACTIVE:
            raise ValidationError("Este vínculo ya no está activo.")

        min_time = relationship.accepted_at or relationship.invited_at
        now = max(timezone.now(), min_time)
        default_reason = "Invitación cancelada por el entrenador" if relationship.accepted_at is None else "Vínculo finalizado"

        relationship.status = CoachingRelationship.Status.ENDED
        relationship.ended_at = now
        relationship.ended_by = actor
        relationship.status_reason = (reason or "").strip() or default_reason
        relationship.save(update_fields=["status", "ended_at", "ended_by", "status_reason", "updated_at"])

        active_grants = DataAccessGrant.objects.select_for_update().filter(
            relationship=relationship,
            revoked_at__isnull=True,
        )
        for grant in active_grants:
            grant.revoked_at = max(now, grant.granted_at)
            grant.revoked_by = actor
            grant.revocation_reason = "Vínculo finalizado"
            grant.save(update_fields=["revoked_at", "revoked_by", "revocation_reason", "updated_at"])

        return relationship


def _set_category_grant_locked(*, relationship, actor, category, can_view, can_edit, reason=""):
    current = (
        DataAccessGrant.objects.select_for_update()
        .filter(relationship=relationship, category=category, revoked_at__isnull=True)
        .first()
    )

    if not can_view and not can_edit:
        if current is not None:
            current.revoked_at = max(timezone.now(), current.granted_at)
            current.revoked_by = actor
            current.revocation_reason = (reason or "").strip() or "Revocado por el atleta"
            current.save(update_fields=["revoked_at", "revoked_by", "revocation_reason", "updated_at"])
            return None
        if relationship.status != CoachingRelationship.Status.ACTIVE:
            raise ValidationError("Solo se pueden modificar permisos en un vínculo activo.")
        return None

    if relationship.status != CoachingRelationship.Status.ACTIVE or relationship.ended_at is not None:
        raise ValidationError("Solo se pueden otorgar permisos en un vínculo activo.")
    if not (relationship.coach.user.is_active and relationship.athlete.user.is_active):
        raise ValidationError("Las cuentas del vínculo deben estar activas para otorgar permisos.")

    if current is not None and current.can_view == can_view and current.can_edit == can_edit:
        return current

    now = timezone.now()
    if current is not None:
        revoked_at = max(now, current.granted_at)
        current.revoked_at = revoked_at
        current.revoked_by = actor
        current.revocation_reason = (reason or "").strip() or "Actualización de nivel de permiso"
        current.save(update_fields=["revoked_at", "revoked_by", "revocation_reason", "updated_at"])
        now = max(timezone.now(), revoked_at)

    return DataAccessGrant.objects.create(
        relationship=relationship,
        category=category,
        can_view=can_view,
        can_edit=can_edit,
        granted_by=actor,
        granted_at=now,
    )


def set_category_grant(*, relationship_id, actor, category, can_view, can_edit, reason=""):
    """Configura el permiso de una categoría; revoca la versión anterior y crea una nueva si cambia el nivel."""
    if category not in DataAccessGrant.Category.values:
        raise ValidationError("Categoría de permiso no válida.")
    if can_edit and not can_view:
        raise ValidationError("El permiso de edición requiere permiso de lectura.")
    _assert_active_user(actor)

    with transaction.atomic():
        relationship = (
            CoachingRelationship.objects.select_for_update()
            .select_related("coach__user", "athlete__user")
            .get(pk=relationship_id)
        )
        _assert_active_user(actor)
        if actor.pk != relationship.athlete_id or not AthleteProfile.objects.filter(pk=actor.pk).exists():
            raise PermissionDenied("Solo el atleta titular puede administrar los permisos de acceso.")

        return _set_category_grant_locked(
            relationship=relationship,
            actor=actor,
            category=category,
            can_view=can_view,
            can_edit=can_edit,
            reason=reason,
        )


def revoke_category_grant(*, relationship_id, actor, category, reason=""):
    """Revoca inmediatamente el permiso vigente de una categoría, conservando el registro histórico."""
    if category not in DataAccessGrant.Category.values:
        raise ValidationError("Categoría de permiso no válida.")
    _assert_active_user(actor)

    with transaction.atomic():
        relationship = CoachingRelationship.objects.select_for_update().get(pk=relationship_id)
        _assert_active_user(actor)
        if actor.pk != relationship.athlete_id or not AthleteProfile.objects.filter(pk=actor.pk).exists():
            raise PermissionDenied("Solo el atleta titular puede revocar permisos.")

        current = (
            DataAccessGrant.objects.select_for_update()
            .filter(relationship=relationship, category=category, revoked_at__isnull=True)
            .first()
        )
        if current is None:
            return None

        current.revoked_at = max(timezone.now(), current.granted_at)
        current.revoked_by = actor
        current.revocation_reason = (reason or "").strip() or "Revocado por el atleta"
        current.save(update_fields=["revoked_at", "revoked_by", "revocation_reason", "updated_at"])
        return current


def update_relationship_grants(*, relationship_id, actor, levels_by_category, reason=""):
    """Actualiza atómicamente los permisos de múltiples categorías en un vínculo."""
    _assert_active_user(actor)
    validated = {}
    for category, level in levels_by_category.items():
        if category not in DataAccessGrant.Category.values:
            raise ValidationError("Categoría de permiso no válida.")
        if level not in ACCESS_LEVEL_MAP:
            raise ValidationError("Nivel de permiso no válido.")
        validated[category] = ACCESS_LEVEL_MAP[level]

    with transaction.atomic():
        relationship = (
            CoachingRelationship.objects.select_for_update()
            .select_related("coach__user", "athlete__user")
            .get(pk=relationship_id)
        )
        _assert_active_user(actor)
        if actor.pk != relationship.athlete_id or not AthleteProfile.objects.filter(pk=actor.pk).exists():
            raise PermissionDenied("Solo el atleta titular puede administrar los permisos de acceso.")

        results = {}
        for category in DataAccessGrant.Category.values:
            if category in validated:
                can_view, can_edit = validated[category]
                results[category] = _set_category_grant_locked(
                    relationship=relationship,
                    actor=actor,
                    category=category,
                    can_view=can_view,
                    can_edit=can_edit,
                    reason=reason,
                )
        return results


def require_coach_relationship_access(user, athlete_profile, *, lock=False):
    """Exige en backend que el entrenador esté activo y tenga vínculo active con el atleta."""
    _assert_active_user(user)
    if not CoachProfile.objects.filter(pk=user.pk, user__is_active=True).exists():
        raise PermissionDenied("Tu cuenta no tiene un perfil de entrenador activo.")
    if not AthleteProfile.objects.filter(pk=athlete_profile.pk, user__is_active=True).exists():
        raise PermissionDenied("El perfil de atleta no está disponible.")

    qs = CoachingRelationship.objects.select_related("coach__user", "athlete__user").filter(
        coach_id=user.pk,
        athlete_id=athlete_profile.pk,
        status=CoachingRelationship.Status.ACTIVE,
        ended_at__isnull=True,
    )
    if lock:
        qs = qs.select_for_update()
    relationship = qs.first()
    if relationship is None:
        raise PermissionDenied("No tienes un vínculo activo con este atleta.")
    return relationship


def require_athlete_access(user, athlete_profile, category, *, require_edit=False, lock=False):
    """Valida autorización en backend: atleta dueño o entrenador con vínculo activo y grant vigente."""
    if category not in DataAccessGrant.Category.values:
        raise ValidationError("Categoría de permiso no válida.")
    _assert_active_user(user)
    if not AthleteProfile.objects.filter(pk=athlete_profile.pk, user__is_active=True).exists():
        raise PermissionDenied("El perfil de atleta no está disponible.")

    if user.pk == athlete_profile.pk:
        if lock:
            AthleteProfile.objects.select_for_update().filter(pk=athlete_profile.pk).first()
        return None

    relationship = require_coach_relationship_access(user, athlete_profile, lock=lock)
    grant_qs = DataAccessGrant.objects.filter(
        relationship=relationship,
        category=category,
        revoked_at__isnull=True,
        can_view=True,
    )
    if require_edit:
        grant_qs = grant_qs.filter(can_edit=True)
    if lock:
        grant_qs = grant_qs.select_for_update()

    if not grant_qs.exists():
        action = "editar" if require_edit else "consultar"
        raise PermissionDenied(f"No tienes permiso vigente para {action} esta categoría.")
    return relationship


def has_athlete_access(user, athlete_profile, category, *, require_edit=False):
    try:
        require_athlete_access(user, athlete_profile, category, require_edit=require_edit)
        return True
    except (PermissionDenied, ValidationError):
        return False


def get_authorized_athletes_for_coach(user, category=None, *, require_edit=False, include_self=True):
    """Retorna atletas vinculados autorizados para el entrenador e incluye su propio perfil si existe."""
    if not user or not getattr(user, "is_authenticated", False):
        return AthleteProfile.objects.none()
    if not CoachProfile.objects.filter(pk=user.pk, user__is_active=True).exists():
        return AthleteProfile.objects.none()

    rel_filter = Q(
        coaching_relationships__coach_id=user.pk,
        coaching_relationships__status=CoachingRelationship.Status.ACTIVE,
        coaching_relationships__ended_at__isnull=True,
    )
    if category is not None:
        if category not in DataAccessGrant.Category.values:
            return AthleteProfile.objects.none()
        rel_filter &= Q(
            coaching_relationships__access_grants__category=category,
            coaching_relationships__access_grants__revoked_at__isnull=True,
            coaching_relationships__access_grants__can_view=True,
        )
        if require_edit:
            rel_filter &= Q(coaching_relationships__access_grants__can_edit=True)

    combined_filter = (Q(pk=user.pk) | rel_filter) if include_self else rel_filter
    return (
        AthleteProfile.objects.select_related("user")
        .filter(user__is_active=True)
        .filter(combined_filter)
        .distinct()
        .order_by("user__first_name", "user__last_name", "user__email")
    )


def ensure_coach_self_athlete_profile(user):
    """Activa el perfil de atleta en una cuenta de entrenador para permitir el autoentrenamiento."""
    _assert_active_user(user)
    if not CoachProfile.objects.filter(pk=user.pk, user__is_active=True).exists():
        raise PermissionDenied("Tu cuenta debe tener un perfil de entrenador activo para habilitar el autoentrenamiento.")
    with transaction.atomic():
        locked_user = User.objects.select_for_update().get(pk=user.pk)
        profile, _ = AthleteProfile.objects.get_or_create(user=locked_user)
        return profile


def create_athlete_goal(*, actor, athlete_profile, data):
    """Registra un objetivo deportivo estructurado validando autorización training."""
    with transaction.atomic():
        require_athlete_access(actor, athlete_profile, DataAccessGrant.Category.TRAINING, require_edit=True, lock=True)
        starts_on = data.get("starts_on") or timezone.localdate()
        ends_on = data.get("ends_on")
        if ends_on is not None and ends_on < starts_on:
            raise ValidationError("La fecha objetivo no puede ser anterior a la fecha de inicio.")

        source = (
            RecordSource.ATHLETE_MANUAL if actor.pk == athlete_profile.pk else RecordSource.COACH_MANUAL
        )
        return AthleteGoal.objects.create(
            athlete=athlete_profile,
            goal_type=data["goal_type"],
            priority=data.get("priority", AthleteGoal.Priority.PRIMARY),
            title=data["title"].strip(),
            description=(data.get("description") or "").strip(),
            target_metric=(data.get("target_metric") or "").strip(),
            starts_on=starts_on,
            ends_on=ends_on,
            status=AthleteGoal.Status.ACTIVE,
            source=source,
            created_by=actor,
        )


def update_athlete_goal_status(*, actor, goal_id, status, reason=""):
    """Actualiza el estado de un objetivo del atleta preservando quién y por qué lo cambió."""
    if status not in AthleteGoal.Status.values:
        raise ValidationError("Estado de objetivo no válido.")
    with transaction.atomic():
        goal = AthleteGoal.objects.select_for_update().select_related("athlete__user").get(pk=goal_id)
        require_athlete_access(actor, goal.athlete, DataAccessGrant.Category.TRAINING, require_edit=True, lock=True)
        goal.status = status
        goal.updated_by = actor
        goal.status_reason = (reason or "").strip()
        goal.save(update_fields=["status", "updated_by", "status_reason", "updated_at"])
        return goal


def save_new_athlete_context(*, actor, athlete_profile, data, weekdays=(), equipment_items=()):
    """Cierra la versión vigente anterior y registra un nuevo contexto estructurado del atleta."""
    with transaction.atomic():
        require_athlete_access(actor, athlete_profile, DataAccessGrant.Category.TRAINING, require_edit=True, lock=True)
        valid_from = data.get("valid_from") or timezone.localdate()

        session_duration = data.get("session_duration_minutes")
        if session_duration is not None and session_duration < 1:
            raise ValidationError("La duración de la sesión debe ser mayor a cero.")
        sessions_per_week = data.get("target_sessions_per_week")
        if sessions_per_week is not None and not (1 <= sessions_per_week <= 14):
            raise ValidationError("Las sesiones por semana deben estar entre 1 y 14.")

        current_contexts = AthleteContext.objects.select_for_update().filter(
            athlete=athlete_profile,
            valid_to__isnull=True,
        )
        for prev in current_contexts:
            prev.valid_to = max(valid_from, prev.valid_from)
            prev.save(update_fields=["valid_to", "updated_at"])

        source = (
            RecordSource.ATHLETE_MANUAL if actor.pk == athlete_profile.pk else RecordSource.COACH_MANUAL
        )
        context = AthleteContext.objects.create(
            athlete=athlete_profile,
            training_location=data["training_location"],
            target_sessions_per_week=sessions_per_week,
            session_duration_minutes=session_duration,
            preferred_time_of_day=data.get("preferred_time_of_day", AthleteContext.PreferredTime.FLEXIBLE),
            daily_activity_level=data.get("daily_activity_level", AthleteContext.DailyActivityLevel.MODERATELY_ACTIVE),
            preferences=(data.get("preferences") or "").strip(),
            declared_limitations=(data.get("declared_limitations") or "").strip(),
            cardio_availability_notes=(data.get("cardio_availability_notes") or "").strip(),
            valid_from=valid_from,
            valid_to=None,
            source=source,
            created_by=actor,
        )

        seen_days = set()
        for day in weekdays:
            day_int = int(day)
            if not (1 <= day_int <= 7):
                raise ValidationError("Día de la semana no válido.")
            if day_int not in seen_days:
                seen_days.add(day_int)
                ContextAvailableDay.objects.create(context=context, weekday=day_int)

        seen_eq = set()
        for item in equipment_items:
            eq = item if isinstance(item, Equipment) else Equipment.objects.get(pk=item)
            if eq.pk not in seen_eq:
                seen_eq.add(eq.pk)
                ContextEquipment.objects.create(context=context, equipment=eq)

        return context


def get_athlete_training_profile_data(athlete_profile):
    """Obtiene contexto actual, historial de contextos y objetivos del atleta."""
    contexts = list(
        AthleteContext.objects.filter(athlete=athlete_profile)
        .select_related("created_by")
        .prefetch_related("available_days", "equipment_items__equipment")
        .order_by("-valid_from", "-created_at")
    )
    current_context = next((c for c in contexts if c.valid_to is None), None)
    if current_context is None and contexts:
        current_context = contexts[0]
    context_history = [c for c in contexts if c != current_context]

    goals = list(
        AthleteGoal.objects.filter(athlete=athlete_profile)
        .select_related("created_by", "updated_by")
        .order_by("-starts_on", "-created_at")
    )
    active_goals = [g for g in goals if g.status == AthleteGoal.Status.ACTIVE]
    past_goals = [g for g in goals if g.status != AthleteGoal.Status.ACTIVE]
    return {
        "current_context": current_context,
        "context_history": context_history,
        "active_goals": active_goals,
        "past_goals": past_goals,
    }


def get_active_grants_by_category(relationship):
    grants = {
        grant.category: grant
        for grant in DataAccessGrant.objects.filter(relationship=relationship, revoked_at__isnull=True)
    }
    rows = []
    for category_value, category_label in DataAccessGrant.Category.choices:
        grant = grants.get(category_value)
        if grant is None or not grant.can_view:
            level = "none"
        elif grant.can_edit:
            level = "edit"
        else:
            level = "view"
        rows.append(
            {
                "category": category_value,
                "label": category_label,
                "grant": grant,
                "level": level,
                "level_label": ACCESS_LEVEL_LABELS[level],
                "can_view": level in ("view", "edit"),
                "can_edit": level == "edit",
            }
        )
    return rows


def build_athlete_coaching_context(user):
    from .forms import AthletePermissionsForm

    relationships = list(
        CoachingRelationship.objects.filter(athlete_id=user.pk)
        .select_related("coach__user", "athlete__user", "invited_by", "responded_by", "ended_by")
        .prefetch_related("access_grants__granted_by", "access_grants__revoked_by")
        .order_by("-invited_at", "-created_at")
    )
    pending_received = []
    active_entries = []
    history_relationships = []

    for rel in relationships:
        if rel.status == CoachingRelationship.Status.PENDING:
            pending_received.append(rel)
        elif rel.status == CoachingRelationship.Status.ACTIVE:
            grants_summary = get_active_grants_by_category(rel)
            initial = {row["category"]: row["level"] for row in grants_summary}
            active_entries.append(
                {
                    "relationship": rel,
                    "grants_summary": grants_summary,
                    "form": AthletePermissionsForm(initial=initial, prefix=f"grants-{rel.pk}"),
                    "grant_history": list(rel.access_grants.all()),
                }
            )
        else:
            history_relationships.append(rel)

    return {
        "pending_received": pending_received,
        "active_relationships": active_entries,
        "history_relationships": history_relationships,
    }


def build_coach_coaching_context(user, invite_form=None):
    from .forms import RelationshipInviteForm

    relationships = list(
        CoachingRelationship.objects.filter(coach_id=user.pk)
        .select_related("coach__user", "athlete__user", "invited_by", "responded_by", "ended_by")
        .order_by("-invited_at", "-created_at")
    )
    pending_sent = []
    active_entries = []
    history_relationships = []

    for rel in relationships:
        if rel.status == CoachingRelationship.Status.PENDING:
            pending_sent.append(rel)
        elif rel.status == CoachingRelationship.Status.ACTIVE:
            active_entries.append(
                {
                    "relationship": rel,
                    "grants_summary": get_active_grants_by_category(rel),
                }
            )
        else:
            history_relationships.append(rel)

    return {
        "invite_form": invite_form or RelationshipInviteForm(prefix="coach-invite"),
        "pending_sent": pending_sent,
        "active_relationships": active_entries,
        "history_relationships": history_relationships,
    }


def create_coach_observation(*, actor, athlete_profile, category, title, text, recorded_at=None):
    """Registra una observación cualitativa acotada por categoría y autorización vigente."""
    if category not in DataAccessGrant.Category.values:
        raise ValidationError("Categoría de observación inválida.")
    require_athlete_access(actor, athlete_profile, category, require_edit=True)

    clean_title = (title or "").strip()
    clean_text = (text or "").strip()
    if not clean_title:
        raise ValidationError("El título breve de la observación es obligatorio.")
    if not clean_text:
        raise ValidationError("El texto de la observación es obligatorio.")

    return CoachObservation.objects.create(
        athlete=athlete_profile,
        author=actor,
        category=category,
        recorded_at=recorded_at or timezone.now(),
        title=clean_title,
        text=clean_text,
    )


def get_viewable_categories_for_viewer(viewer, athlete_profile):
    """Retorna el conjunto de categorías actualmente visibles para `viewer` sobre `athlete_profile`."""
    _assert_active_user(viewer)
    if viewer.is_staff or viewer.pk == athlete_profile.pk:
        return set(DataAccessGrant.Category.values)

    rel = CoachingRelationship.objects.filter(
        coach_id=viewer.pk,
        athlete_id=athlete_profile.pk,
        status=CoachingRelationship.Status.ACTIVE,
        ended_at__isnull=True,
    ).first()
    if rel is None:
        return set()
    return set(
        DataAccessGrant.objects.filter(
            relationship=rel,
            revoked_at__isnull=True,
            can_view=True,
        ).values_list("category", flat=True)
    )


def get_visible_observations_for_viewer(viewer, athlete_profile):
    """Devuelve observaciones solo para categorías vigentes; ser autor nunca da acceso perpetuo."""
    allowed_categories = get_viewable_categories_for_viewer(viewer, athlete_profile)
    if not allowed_categories:
        return []
    return list(
        CoachObservation.objects.filter(
            athlete=athlete_profile,
            category__in=allowed_categories,
        )
        .select_related("author")
        .order_by("-recorded_at", "-created_at")
    )


def build_athlete_alerts(athlete_profile, allowed_categories, reference_date=None):
    """Genera alertas objetivas de adherencia, esfuerzo, descanso y molestias según permisos vigentes."""
    ref_date = reference_date or timezone.localdate()
    alerts = []

    if DataAccessGrant.Category.TRAINING in allowed_categories:
        from training.models import TrainingPlan
        from workouts.models import WorkoutSession

        has_active_plan = TrainingPlan.objects.filter(
            athlete=athlete_profile,
            status=TrainingPlan.Status.ACTIVE,
        ).exists()
        latest_completed = (
            WorkoutSession.objects.filter(
                athlete=athlete_profile,
                status=WorkoutSession.Status.COMPLETED,
            )
            .order_by("-started_at")
            .first()
        )
        if has_active_plan:
            if latest_completed is None:
                alerts.append(
                    {
                        "severity": "warning",
                        "category": DataAccessGrant.Category.TRAINING,
                        "code": "no_completed_workouts",
                        "title": "Sin entrenamientos completados",
                        "message": "Tiene un plan activo pero aún no completó sesiones.",
                    }
                )
            else:
                gap_days = (ref_date - timezone.localtime(latest_completed.started_at).date()).days
                if gap_days > 5:
                    alerts.append(
                        {
                            "severity": "warning",
                            "category": DataAccessGrant.Category.TRAINING,
                            "code": "adherence_gap",
                            "title": "Adherencia en alerta",
                            "message": f"Han pasado {gap_days} días desde su última sesión completada.",
                        }
                    )

        seven_days_ago = timezone.now() - timedelta(days=7)
        high_rpe_session = (
            WorkoutSession.objects.filter(
                athlete=athlete_profile,
                status=WorkoutSession.Status.COMPLETED,
                started_at__gte=seven_days_ago,
            )
            .annotate(avg_rpe=Avg("exercises__sets__actual_rpe", filter=Q(exercises__sets__status="completed")))
            .filter(Q(session_rpe__gte=9) | Q(avg_rpe__gte=9))
            .order_by("-started_at")
            .first()
        )
        if high_rpe_session is not None:
            alerts.append(
                {
                    "severity": "info",
                    "category": DataAccessGrant.Category.TRAINING,
                    "code": "high_rpe",
                    "title": "Carga / RPE elevado",
                    "message": f"Sesión con RPE promedio ≥ 9 el {timezone.localtime(high_rpe_session.started_at):%d/%m}.",
                }
            )

    if DataAccessGrant.Category.WELLNESS in allowed_categories:
        from wellness.models import DailyCheckIn, DiscomfortReport

        recent_checkins = list(
            DailyCheckIn.objects.filter(
                athlete=athlete_profile,
                date__gte=ref_date - timedelta(days=6),
            ).order_by("-date")
        )
        if recent_checkins:
            latest_ci = recent_checkins[0]
            if latest_ci.sleep_hours is not None and latest_ci.sleep_hours < 6:
                alerts.append(
                    {
                        "severity": "warning",
                        "category": DataAccessGrant.Category.WELLNESS,
                        "code": "low_sleep",
                        "title": "Sueño reducido",
                        "message": f"Último check-in ({latest_ci.date:%d/%m}): {latest_ci.sleep_hours} h de sueño (< 6 h).",
                    }
                )
            if latest_ci.stress_level is not None and latest_ci.stress_level >= 4:
                alerts.append(
                    {
                        "severity": "warning",
                        "category": DataAccessGrant.Category.WELLNESS,
                        "code": "high_stress",
                        "title": "Estrés elevado",
                        "message": f"Último check-in ({latest_ci.date:%d/%m}): estrés {latest_ci.stress_level}/5.",
                    }
                )

        fourteen_days_ago = timezone.now() - timedelta(days=14)
        high_discomfort = (
            DiscomfortReport.objects.filter(
                athlete=athlete_profile,
                reported_at__gte=fourteen_days_ago,
                intensity__gte=6,
            )
            .order_by("-intensity", "-reported_at")
            .first()
        )
        if high_discomfort is not None:
            alerts.append(
                {
                    "severity": "danger",
                    "category": DataAccessGrant.Category.WELLNESS,
                    "code": "high_discomfort",
                    "title": "Molestia relevante",
                    "message": (
                        f"{high_discomfort.get_body_area_display()} ({high_discomfort.get_side_display()}) "
                        f"intensidad {high_discomfort.intensity}/10."
                    ),
                }
            )

    return alerts
