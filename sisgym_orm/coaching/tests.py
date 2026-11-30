from datetime import date, timedelta
from decimal import Decimal
import threading

from django.core.exceptions import PermissionDenied, ValidationError
from django.db import IntegrityError, connections, transaction
from django.db.models.deletion import ProtectedError
from django.test import Client, TestCase, TransactionTestCase
from django.urls import reverse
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
from .services import (
    accept_relationship,
    build_athlete_alerts,
    create_athlete_goal,
    create_coach_observation,
    create_relationship_invitation,
    end_relationship,
    get_authorized_athletes_for_coach,
    get_visible_observations_for_viewer,
    has_athlete_access,
    reject_relationship,
    require_athlete_access,
    require_coach_relationship_access,
    revoke_category_grant,
    save_new_athlete_context,
    set_category_grant,
)


class CoachingIntegrityTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.coach_user = User.objects.create_user("coach@example.com", "Pass-12345")
        cls.coach = CoachProfile.objects.create(user=cls.coach_user, display_name="Entrenador Uno")

        cls.athlete_user = User.objects.create_user("athlete@example.com", "Pass-12345", first_name="Ana")
        cls.athlete = AthleteProfile.objects.create(user=cls.athlete_user)

        cls.both_user = User.objects.create_user("both@example.com", "Pass-12345", first_name="Beto")
        cls.both_coach = CoachProfile.objects.create(user=cls.both_user, display_name="Beto Coach")
        cls.both_athlete = AthleteProfile.objects.create(user=cls.both_user)

    def test_self_relationship_rejected_by_service_and_database(self):
        with self.assertRaises(ValidationError):
            create_relationship_invitation(
                actor=self.both_user,
                coach_profile=self.both_coach,
                athlete_profile=self.both_athlete,
            )
        with self.assertRaises(IntegrityError), transaction.atomic():
            CoachingRelationship.objects.create(
                coach=self.both_coach,
                athlete=self.both_athlete,
                invited_by=self.both_user,
            )

    def test_duplicate_pending_or_active_rejected_but_relink_after_end_or_reject_allowed(self):
        rel = create_relationship_invitation(
            actor=self.coach_user,
            coach_profile=self.coach,
            athlete_profile=self.athlete,
            invitation_note="Primera invitación",
        )
        # Un atleta no puede invitar ni duplicar invitación
        with self.assertRaises(PermissionDenied):
            create_relationship_invitation(
                actor=self.athlete_user,
                coach_profile=self.coach,
                athlete_profile=self.athlete,
            )
        with self.assertRaises(ValidationError):
            create_relationship_invitation(
                actor=self.coach_user,
                coach_profile=self.coach,
                athlete_profile=self.athlete,
            )
        with self.assertRaises(IntegrityError), transaction.atomic():
            CoachingRelationship.objects.create(
                coach=self.coach,
                athlete=self.athlete,
                invited_by=self.coach_user,
                status=CoachingRelationship.Status.PENDING,
            )

        reject_relationship(relationship_id=rel.pk, actor=self.athlete_user, reason="Sin cupo ahora")
        rel2 = create_relationship_invitation(
            actor=self.coach_user,
            coach_profile=self.coach,
            athlete_profile=self.athlete,
            invitation_note="Segunda invitación",
        )
        accept_relationship(relationship_id=rel2.pk, actor=self.athlete_user)

        with self.assertRaises(ValidationError):
            create_relationship_invitation(
                actor=self.coach_user,
                coach_profile=self.coach,
                athlete_profile=self.athlete,
            )

        end_relationship(relationship_id=rel2.pk, actor=self.athlete_user, reason="Fin de temporada")
        rel3 = create_relationship_invitation(
            actor=self.coach_user,
            coach_profile=self.coach,
            athlete_profile=self.athlete,
        )
        self.assertEqual(CoachingRelationship.objects.filter(coach=self.coach, athlete=self.athlete).count(), 3)
        self.assertEqual(rel3.status, CoachingRelationship.Status.PENDING)

    def test_relationship_database_check_constraints(self):
        now = timezone.now()
        # Invitador no puede ser el atleta ni un tercero
        for invalid_inviter in (self.athlete_user, self.both_user):
            with self.assertRaises(IntegrityError), transaction.atomic():
                CoachingRelationship.objects.create(
                    coach=self.coach,
                    athlete=self.athlete,
                    invited_by=invalid_inviter,
                )
        # Estado activo sin accepted_at
        with self.assertRaises(IntegrityError), transaction.atomic():
            CoachingRelationship.objects.create(
                coach=self.coach,
                athlete=self.athlete,
                invited_by=self.coach_user,
                status=CoachingRelationship.Status.ACTIVE,
            )
        # responded_by igual al entrenador (invitador)
        with self.assertRaises(IntegrityError), transaction.atomic():
            CoachingRelationship.objects.create(
                coach=self.coach,
                athlete=self.athlete,
                invited_by=self.coach_user,
                responded_by=self.coach_user,
                accepted_at=now,
                status=CoachingRelationship.Status.ACTIVE,
            )
        # accepted_at anterior a invited_at
        with self.assertRaises(IntegrityError), transaction.atomic():
            CoachingRelationship.objects.create(
                coach=self.coach,
                athlete=self.athlete,
                invited_by=self.coach_user,
                invited_at=now,
                responded_by=self.athlete_user,
                accepted_at=now - timedelta(minutes=5),
                status=CoachingRelationship.Status.ACTIVE,
            )

    def test_data_access_grant_constraints_and_protection(self):
        rel = create_relationship_invitation(
            actor=self.coach_user,
            coach_profile=self.coach,
            athlete_profile=self.athlete,
        )
        accept_relationship(relationship_id=rel.pk, actor=self.athlete_user)

        with self.assertRaises(IntegrityError), transaction.atomic():
            DataAccessGrant.objects.create(
                relationship=rel,
                category=DataAccessGrant.Category.TRAINING,
                can_view=False,
                can_edit=True,
                granted_by=self.athlete_user,
            )

        now = timezone.now()
        grant = DataAccessGrant.objects.create(
            relationship=rel,
            category=DataAccessGrant.Category.TRAINING,
            can_view=True,
            can_edit=False,
            granted_by=self.athlete_user,
            granted_at=now,
        )

        with self.assertRaises(IntegrityError), transaction.atomic():
            DataAccessGrant.objects.create(
                relationship=rel,
                category=DataAccessGrant.Category.TRAINING,
                can_view=True,
                can_edit=True,
                granted_by=self.athlete_user,
                granted_at=now,
            )

        with self.assertRaises(IntegrityError), transaction.atomic():
            DataAccessGrant.objects.filter(pk=grant.pk).update(revoked_at=now - timedelta(minutes=1))

        with self.assertRaises(ProtectedError):
            self.coach.delete()
        with self.assertRaises(ProtectedError):
            self.athlete.delete()
        with self.assertRaises(ProtectedError):
            rel.delete()

    def test_goal_and_context_database_constraints(self):
        with self.assertRaises(IntegrityError), transaction.atomic():
            AthleteGoal.objects.create(
                athlete=self.athlete,
                goal_type=AthleteGoal.GoalType.STRENGTH,
                title="Meta inválida",
                starts_on=date(2026, 11, 20),
                ends_on=date(2026, 11, 10),
                created_by=self.athlete_user,
            )

        ctx = AthleteContext.objects.create(
            athlete=self.athlete,
            training_location=AthleteContext.TrainingLocation.COMMERCIAL_GYM,
            session_duration_minutes=60,
            target_sessions_per_week=4,
            created_by=self.athlete_user,
        )
        ContextAvailableDay.objects.create(context=ctx, weekday=1)
        with self.assertRaises(IntegrityError), transaction.atomic():
            ContextAvailableDay.objects.create(context=ctx, weekday=1)
        with self.assertRaises(IntegrityError), transaction.atomic():
            ContextAvailableDay.objects.create(context=ctx, weekday=8)

        eq = Equipment.objects.first()
        ContextEquipment.objects.create(context=ctx, equipment=eq, max_weight_kg=40)
        with self.assertRaises(IntegrityError), transaction.atomic():
            ContextEquipment.objects.create(context=ctx, equipment=eq)
        with self.assertRaises(IntegrityError), transaction.atomic():
            AthleteContext.objects.create(
                athlete=self.athlete,
                session_duration_minutes=0,
                created_by=self.athlete_user,
            )


class CoachingWorkflowAndPermissionsTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.coach_user = User.objects.create_user("coach@example.com", "A-secure-password-42", first_name="Carlos")
        cls.coach = CoachProfile.objects.create(user=cls.coach_user, display_name="Coach Carlos")

        cls.other_coach_user = User.objects.create_user("coach2@example.com", "A-secure-password-42")
        cls.other_coach = CoachProfile.objects.create(user=cls.other_coach_user, display_name="Coach Dos")

        cls.athlete_user = User.objects.create_user("athlete@example.com", "A-secure-password-42", first_name="Lucía")
        cls.athlete = AthleteProfile.objects.create(user=cls.athlete_user)

        cls.other_athlete_user = User.objects.create_user("athlete2@example.com", "A-secure-password-42", first_name="Diego")
        cls.other_athlete = AthleteProfile.objects.create(user=cls.other_athlete_user)

    def test_invitation_acceptance_permissions_history_and_immediate_revocation(self):
        self.client.force_login(self.coach_user)
        response = self.client.post(
            reverse("coaching:invite"),
            {
                "role": "coach",
                "email": "  ATHLETE@EXAMPLE.COM  ",
                "invitation_note": "Planificación fuerza",
            },
        )
        self.assertRedirects(response, reverse("dashboard:coach"))
        rel = CoachingRelationship.objects.get(coach=self.coach, athlete=self.athlete)
        self.assertEqual(rel.status, CoachingRelationship.Status.PENDING)
        self.assertEqual(rel.invited_by_id, self.coach_user.pk)
        self.assertEqual(rel.invitation_note, "Planificación fuerza")

        # Quien invitó y un tercero NO pueden aceptar ni rechazar
        self.assertEqual(self.client.post(reverse("coaching:accept", args=[rel.pk])).status_code, 403)
        self.assertEqual(self.client.post(reverse("coaching:reject", args=[rel.pk])).status_code, 403)
        self.client.force_login(self.other_athlete_user)
        self.assertEqual(self.client.post(reverse("coaching:accept", args=[rel.pk])).status_code, 403)

        self.client.force_login(self.coach_user)
        self.assertEqual(self.client.get(reverse("coaching:athlete_detail", args=[self.athlete.pk])).status_code, 403)

        # Solo la atleta invitada acepta; no se conceden permisos automáticos
        self.client.force_login(self.athlete_user)
        self.assertRedirects(
            self.client.post(reverse("coaching:accept", args=[rel.pk]), {"return_role": "athlete"}),
            reverse("dashboard:athlete"),
        )
        rel.refresh_from_db()
        self.assertEqual(rel.status, CoachingRelationship.Status.ACTIVE)
        self.assertEqual(rel.responded_by_id, self.athlete_user.pk)
        self.assertIsNotNone(rel.accepted_at)
        self.assertEqual(rel.access_grants.count(), 0)

        self.client.force_login(self.coach_user)
        detail_res = self.client.get(reverse("coaching:athlete_detail", args=[self.athlete.pk]))
        self.assertEqual(detail_res.status_code, 200)
        self.assertContains(detail_res, "Lucía")
        for cat in DataAccessGrant.Category.values:
            self.assertEqual(
                self.client.get(reverse("coaching:athlete_category", args=[self.athlete.pk, cat])).status_code,
                403,
            )

        # Ni el entrenador ni otro atleta pueden modificar permisos
        self.assertEqual(
            self.client.post(reverse("coaching:update_permissions", args=[rel.pk]), {"training": "edit"}).status_code,
            403,
        )
        self.client.force_login(self.other_athlete_user)
        self.assertEqual(
            self.client.post(reverse("coaching:update_permissions", args=[rel.pk]), {"training": "edit"}).status_code,
            403,
        )

        # La atleta otorga Solo lectura en training y Lectura y edición en measurements
        self.client.force_login(self.athlete_user)
        perm_res = self.client.post(
            reverse("coaching:update_permissions", args=[rel.pk]),
            {
                "training": "view",
                "measurements": "edit",
                "nutrition": "none",
                "wellness": "none",
                "photos": "none",
                "reason": "Inicio evaluación",
            },
        )
        self.assertRedirects(perm_res, reverse("dashboard:athlete"))

        coach_client = Client()
        coach_client.force_login(self.coach_user)
        self.assertEqual(
            coach_client.get(reverse("coaching:athlete_category", args=[self.athlete.pk, "training"])).status_code,
            200,
        )
        self.assertEqual(
            coach_client.post(reverse("coaching:athlete_category", args=[self.athlete.pk, "training"])).status_code,
            403,
        )
        self.assertEqual(
            coach_client.get(reverse("coaching:athlete_category", args=[self.athlete.pk, "measurements"])).status_code,
            200,
        )
        self.assertRedirects(
            coach_client.post(reverse("coaching:athlete_category", args=[self.athlete.pk, "measurements"])),
            reverse("coaching:athlete_category", args=[self.athlete.pk, "measurements"]),
        )

        # Cambiar measurements de edit a view conserva historial y crea fila nueva
        self.client.force_login(self.athlete_user)
        self.client.post(
            reverse("coaching:update_permissions", args=[rel.pk]),
            {
                "training": "view",
                "measurements": "view",
                "nutrition": "none",
                "wellness": "none",
                "photos": "none",
                "reason": "Solo consulta",
            },
        )
        meas_grants = list(rel.access_grants.filter(category="measurements").order_by("created_at"))
        self.assertEqual(len(meas_grants), 2)
        self.assertIsNotNone(meas_grants[0].revoked_at)
        self.assertEqual(meas_grants[0].revocation_reason, "Solo consulta")
        self.assertTrue(meas_grants[0].can_edit)
        self.assertIsNone(meas_grants[1].revoked_at)
        self.assertFalse(meas_grants[1].can_edit)

        self.assertEqual(
            coach_client.post(reverse("coaching:athlete_category", args=[self.athlete.pk, "measurements"])).status_code,
            403,
        )

        # Revocar training bloquea GET inmediato
        self.client.post(
            reverse("coaching:revoke_permission", args=[rel.pk, "training"]),
            {"reason": "Privacidad temporal"},
        )
        self.assertEqual(
            coach_client.get(reverse("coaching:athlete_category", args=[self.athlete.pk, "training"])).status_code,
            403,
        )

        # Finalizar vínculo revoca acceso completo
        self.client.post(reverse("coaching:end", args=[rel.pk]), {"reason": "Cambio de entrenador"})
        rel.refresh_from_db()
        self.assertEqual(rel.status, CoachingRelationship.Status.ENDED)
        self.assertEqual(rel.ended_by_id, self.athlete_user.pk)
        self.assertEqual(coach_client.get(reverse("coaching:athlete_detail", args=[self.athlete.pk])).status_code, 403)
        self.assertEqual(
            coach_client.get(reverse("coaching:athlete_category", args=[self.athlete.pk, "measurements"])).status_code,
            403,
        )
        self.assertFalse(get_authorized_athletes_for_coach(self.coach_user).exists())

    def test_ended_or_pending_relationship_denies_access_even_with_unrevoked_grant_row(self):
        rel = create_relationship_invitation(
            actor=self.coach_user,
            coach_profile=self.coach,
            athlete_profile=self.athlete,
        )
        accept_relationship(relationship_id=rel.pk, actor=self.athlete_user)
        DataAccessGrant.objects.create(
            relationship=rel,
            category=DataAccessGrant.Category.NUTRITION,
            can_view=True,
            can_edit=True,
            granted_by=self.athlete_user,
        )
        CoachingRelationship.objects.filter(pk=rel.pk).update(
            status=CoachingRelationship.Status.ENDED,
            ended_at=timezone.now(),
            ended_by=self.athlete_user,
        )
        self.assertFalse(has_athlete_access(self.coach_user, self.athlete, DataAccessGrant.Category.NUTRITION))
        with self.assertRaises(PermissionDenied):
            require_athlete_access(self.coach_user, self.athlete, DataAccessGrant.Category.NUTRITION, require_edit=True)

    def test_athlete_cannot_invite_coach_and_cross_access_isolation(self):
        # El atleta NO puede enviar invitaciones ni por POST ni por servicio
        self.client.force_login(self.athlete_user)
        self.assertEqual(
            self.client.post(
                reverse("coaching:invite"),
                {"role": "athlete", "email": self.coach_user.email},
            ).status_code,
            403,
        )
        self.assertEqual(
            self.client.post(
                reverse("coaching:invite"),
                {"role": "coach", "email": self.other_athlete_user.email},
            ).status_code,
            403,
        )
        self.assertFalse(CoachingRelationship.objects.exists())

        # El entrenador sí invita al atleta
        rel = create_relationship_invitation(
            actor=self.coach_user,
            coach_profile=self.coach,
            athlete_profile=self.athlete,
        )
        accept_relationship(relationship_id=rel.pk, actor=self.athlete_user)

        # Otro entrenador sin vínculo recibe 403
        self.client.force_login(self.other_coach_user)
        self.assertEqual(self.client.get(reverse("coaching:athlete_detail", args=[self.athlete.pk])).status_code, 403)

        # Otro atleta recibe 403 al intentar ver datos de otro atleta
        self.client.force_login(self.other_athlete_user)
        self.assertEqual(
            self.client.get(reverse("coaching:athlete_category", args=[self.athlete.pk, "training"])).status_code,
            403,
        )

        # El propio atleta siempre tiene acceso completo a sus categorías y a /coaching/my-context/
        self.client.force_login(self.athlete_user)
        self.assertEqual(
            self.client.get(reverse("coaching:athlete_category", args=[self.athlete.pk, "training"])).status_code,
            200,
        )
        self.assertEqual(self.client.get(reverse("coaching:my_context")).status_code, 200)

    def test_athlete_goals_and_context_versioning_and_coach_training_permissions(self):
        rel = create_relationship_invitation(
            actor=self.coach_user,
            coach_profile=self.coach,
            athlete_profile=self.athlete,
        )
        accept_relationship(relationship_id=rel.pk, actor=self.athlete_user)
        eq_barbell = Equipment.objects.get(code="barbell")
        eq_bench = Equipment.objects.get(code="bench")

        # 1. La atleta registra un objetivo y una primera versión de contexto desde su panel
        self.client.force_login(self.athlete_user)
        res_goal = self.client.post(
            reverse("coaching:my_context"),
            {
                "action": "add_goal",
                "goal_type": AthleteGoal.GoalType.STRENGTH,
                "priority": AthleteGoal.Priority.PRIMARY,
                "title": "Press banca 80 kg",
                "target_metric": "80 kg x 5 reps",
                "starts_on": "2026-11-16",
            },
        )
        self.assertRedirects(res_goal, reverse("coaching:my_context"))
        goal = AthleteGoal.objects.get(athlete=self.athlete)
        self.assertEqual(goal.source, RecordSource.ATHLETE_MANUAL)

        res_ctx1 = self.client.post(
            reverse("coaching:my_context"),
            {
                "action": "save_context",
                "training_location": AthleteContext.TrainingLocation.COMMERCIAL_GYM,
                "preferred_time_of_day": AthleteContext.PreferredTime.MORNING,
                "daily_activity_level": AthleteContext.DailyActivityLevel.SEDENTARY,
                "target_sessions_per_week": "4",
                "session_duration_minutes": "60",
                "available_weekdays": ["1", "3", "5", "6"],
                "available_equipment": [str(eq_barbell.pk), str(eq_bench.pk)],
                "valid_from": "2026-11-16",
                "declared_limitations": "Molestia leve en hombro derecho",
            },
        )
        self.assertRedirects(res_ctx1, reverse("coaching:my_context"))
        ctx1 = AthleteContext.objects.get(athlete=self.athlete)
        self.assertIsNone(ctx1.valid_to)
        self.assertEqual(ctx1.available_days.count(), 4)
        self.assertEqual(ctx1.equipment_items.count(), 2)

        # 2. Entrenador con solo lectura ve el contexto y objetivos, pero no puede editar (403)
        set_category_grant(
            relationship_id=rel.pk,
            actor=self.athlete_user,
            category=DataAccessGrant.Category.TRAINING,
            can_view=True,
            can_edit=False,
        )
        self.client.force_login(self.coach_user)
        view_res = self.client.get(reverse("coaching:athlete_category", args=[self.athlete.pk, "training"]))
        self.assertContains(view_res, "Press banca 80 kg")
        self.assertContains(view_res, "Molestia leve en hombro derecho")
        self.assertEqual(
            self.client.post(
                reverse("coaching:athlete_category", args=[self.athlete.pk, "training"]),
                {
                    "action": "add_goal",
                    "goal_type": AthleteGoal.GoalType.HYPERTROPHY,
                    "priority": AthleteGoal.Priority.SECONDARY,
                    "title": "Intento no autorizado",
                    "starts_on": "2026-11-16",
                },
            ).status_code,
            403,
        )

        # 3. Al conceder edición, el entrenador crea un objetivo y una nueva versión de contexto (cerrando la anterior)
        set_category_grant(
            relationship_id=rel.pk,
            actor=self.athlete_user,
            category=DataAccessGrant.Category.TRAINING,
            can_view=True,
            can_edit=True,
        )
        res_coach_ctx = self.client.post(
            reverse("coaching:athlete_category", args=[self.athlete.pk, "training"]),
            {
                "action": "save_context",
                "training_location": AthleteContext.TrainingLocation.HYBRID,
                "preferred_time_of_day": AthleteContext.PreferredTime.EVENING,
                "daily_activity_level": AthleteContext.DailyActivityLevel.MODERATELY_ACTIVE,
                "target_sessions_per_week": "3",
                "session_duration_minutes": "50",
                "available_weekdays": ["2", "4", "6"],
                "available_equipment": [str(eq_barbell.pk)],
                "valid_from": "2026-11-20",
            },
        )
        self.assertRedirects(
            res_coach_ctx,
            reverse("coaching:athlete_category", args=[self.athlete.pk, "training"]),
        )
        ctx1.refresh_from_db()
        self.assertEqual(ctx1.valid_to, date(2026, 11, 20))
        ctx2 = AthleteContext.objects.filter(athlete=self.athlete, valid_to__isnull=True).get()
        self.assertEqual(ctx2.source, RecordSource.COACH_MANUAL)
        self.assertEqual(ctx2.created_by_id, self.coach_user.pk)

        # 4. Tras revocar training, incluso haber creado ctx2 no mantiene acceso
        revoke_category_grant(
            relationship_id=rel.pk,
            actor=self.athlete_user,
            category=DataAccessGrant.Category.TRAINING,
        )
        self.assertEqual(
            self.client.get(reverse("coaching:athlete_category", args=[self.athlete.pk, "training"])).status_code,
            403,
        )

    def test_inactive_user_cannot_access_even_with_active_relationship_and_grant(self):
        rel = create_relationship_invitation(
            actor=self.coach_user,
            coach_profile=self.coach,
            athlete_profile=self.athlete,
        )
        accept_relationship(relationship_id=rel.pk, actor=self.athlete_user)
        set_category_grant(
            relationship_id=rel.pk,
            actor=self.athlete_user,
            category=DataAccessGrant.Category.WELLNESS,
            can_view=True,
            can_edit=True,
        )
        self.assertTrue(has_athlete_access(self.coach_user, self.athlete, DataAccessGrant.Category.WELLNESS, require_edit=True))

        self.coach_user.is_active = False
        self.coach_user.save(update_fields=["is_active", "updated_at"])
        with self.assertRaises(PermissionDenied):
            require_coach_relationship_access(self.coach_user, self.athlete)
        with self.assertRaises(PermissionDenied):
            require_athlete_access(self.coach_user, self.athlete, DataAccessGrant.Category.WELLNESS)

    def test_pending_cancellation_and_rejection_rules_plus_csrf(self):
        self.client.force_login(self.coach_user)
        self.client.post(
            reverse("coaching:invite"),
            {"role": "coach", "email": self.athlete_user.email, "invitation_note": "Evaluación inicial"},
        )
        rel = CoachingRelationship.objects.get(coach=self.coach, athlete=self.athlete)

        self.client.force_login(self.athlete_user)
        self.assertEqual(self.client.post(reverse("coaching:end", args=[rel.pk])).status_code, 403)

        self.client.force_login(self.coach_user)
        self.assertRedirects(
            self.client.post(reverse("coaching:end", args=[rel.pk]), {"reason": "Error de correo"}),
            reverse("dashboard:coach"),
        )
        rel.refresh_from_db()
        self.assertEqual(rel.status, CoachingRelationship.Status.ENDED)
        self.assertEqual(rel.ended_by_id, self.coach_user.pk)
        self.assertEqual(rel.status_reason, "Error de correo")

        self.client.post(reverse("coaching:invite"), {"role": "coach", "email": self.athlete_user.email})
        rel2 = CoachingRelationship.objects.filter(coach=self.coach, athlete=self.athlete, status="pending").get()
        self.client.force_login(self.athlete_user)
        self.assertRedirects(
            self.client.post(reverse("coaching:reject", args=[rel2.pk]), {"reason": "Agenda completa"}),
            reverse("dashboard:athlete"),
        )
        rel2.refresh_from_db()
        self.assertEqual(rel2.status, CoachingRelationship.Status.REJECTED)
        self.assertEqual(rel2.responded_by_id, self.athlete_user.pk)
        self.assertEqual(rel2.status_reason, "Agenda completa")

        csrf_client = Client(enforce_csrf_checks=True)
        csrf_client.force_login(self.coach_user)
        self.assertEqual(
            csrf_client.post(reverse("coaching:invite"), {"role": "coach", "email": self.athlete_user.email}).status_code,
            403,
        )
        csrf_client.force_login(self.athlete_user)
        self.assertEqual(
            csrf_client.post(reverse("coaching:update_permissions", args=[rel2.pk]), {"training": "view"}).status_code,
            403,
        )

    def test_dashboard_panels_render_relationships_and_reject_invalid_invites(self):
        # El panel del atleta ya no muestra formulario para invitar a un entrenador
        self.client.force_login(self.athlete_user)
        athlete_home = self.client.get(reverse("dashboard:athlete"))
        self.assertNotContains(athlete_home, "Invitar a un entrenador")

        self.client.force_login(self.coach_user)
        bad_res = self.client.post(
            reverse("coaching:invite"),
            {"role": "coach", "email": "missing@example.com"},
        )
        self.assertEqual(bad_res.status_code, 200)
        self.assertContains(bad_res, "No encontramos una cuenta de atleta activa")

        self.client.post(
            reverse("coaching:invite"),
            {"role": "coach", "email": self.athlete_user.email, "invitation_note": "Objetivo 10K"},
        )
        coach_panel = self.client.get(reverse("dashboard:coach"))
        self.assertContains(coach_panel, "Objetivo 10K")
        self.assertContains(coach_panel, self.athlete_user.email)

        self.client.force_login(self.athlete_user)
        athlete_panel = self.client.get(reverse("dashboard:athlete"))
        self.assertContains(athlete_panel, "Coach Carlos")
        self.assertContains(athlete_panel, "Aceptar vínculo")

    def test_admin_displays_coaching_models_and_blocks_deletion(self):
        rel = create_relationship_invitation(
            actor=self.coach_user,
            coach_profile=self.coach,
            athlete_profile=self.athlete,
        )
        accept_relationship(relationship_id=rel.pk, actor=self.athlete_user)
        grant = set_category_grant(
            relationship_id=rel.pk,
            actor=self.athlete_user,
            category=DataAccessGrant.Category.PHOTOS,
            can_view=True,
            can_edit=False,
        )
        goal = create_athlete_goal(
            actor=self.athlete_user,
            athlete_profile=self.athlete,
            data={"goal_type": AthleteGoal.GoalType.HABIT, "title": "Constancia"},
        )
        ctx = save_new_athlete_context(
            actor=self.athlete_user,
            athlete_profile=self.athlete,
            data={"training_location": AthleteContext.TrainingLocation.HOME_GYM},
        )
        admin_user = User.objects.create_superuser("admin@example.com", "A-secure-password-42")
        self.client.force_login(admin_user)
        for url_name in (
            "admin:coaching_coachingrelationship_changelist",
            "admin:coaching_dataaccessgrant_changelist",
            "admin:coaching_athletegoal_changelist",
            "admin:coaching_athletecontext_changelist",
        ):
            self.assertEqual(self.client.get(reverse(url_name)).status_code, 200)
        self.assertEqual(
            self.client.get(reverse("admin:coaching_coachingrelationship_delete", args=[rel.pk])).status_code,
            403,
        )
        self.assertEqual(
            self.client.get(reverse("admin:coaching_dataaccessgrant_delete", args=[grant.pk])).status_code,
            403,
        )
        self.assertEqual(
            self.client.get(reverse("admin:coaching_athletegoal_delete", args=[goal.pk])).status_code,
            403,
        )
        self.assertEqual(
            self.client.get(reverse("admin:coaching_athletecontext_delete", args=[ctx.pk])).status_code,
            403,
        )


class CoachingConcurrencyTests(TransactionTestCase):
    def setUp(self):
        self.coach_user = User.objects.create_user("conc_coach@example.com", "Pass-12345")
        self.coach = CoachProfile.objects.create(user=self.coach_user, display_name="Coach Concurrencia")
        self.athlete_user = User.objects.create_user("conc_athlete@example.com", "Pass-12345")
        self.athlete = AthleteProfile.objects.create(user=self.athlete_user)

    def test_concurrent_invitations_between_same_pair_create_only_one_relationship(self):
        barrier = threading.Barrier(2)
        results = []
        errors = []
        lock = threading.Lock()

        def worker():
            try:
                barrier.wait(timeout=5)
                rel = create_relationship_invitation(
                    actor=self.coach_user,
                    coach_profile=self.coach,
                    athlete_profile=self.athlete,
                )
                with lock:
                    results.append(rel.pk)
            except Exception as exc:
                with lock:
                    errors.append(exc)
            finally:
                connections.close_all()

        t1 = threading.Thread(target=worker)
        t2 = threading.Thread(target=worker)
        t1.start()
        t2.start()
        t1.join(timeout=10)
        t2.join(timeout=10)

        self.assertEqual(len(results), 1, f"Resultados: {results}, errores: {errors}")
        self.assertEqual(len(errors), 1)
        self.assertIsInstance(errors[0], ValidationError)
        self.assertEqual(
            CoachingRelationship.objects.filter(
                coach=self.coach,
                athlete=self.athlete,
                status=CoachingRelationship.Status.PENDING,
            ).count(),
            1,
        )

    def test_concurrent_grant_revocation_and_locked_coach_write_serialize_cleanly(self):
        rel = create_relationship_invitation(
            actor=self.coach_user,
            coach_profile=self.coach,
            athlete_profile=self.athlete,
        )
        accept_relationship(relationship_id=rel.pk, actor=self.athlete_user)
        set_category_grant(
            relationship_id=rel.pk,
            actor=self.athlete_user,
            category=DataAccessGrant.Category.TRAINING,
            can_view=True,
            can_edit=True,
        )

        barrier = threading.Barrier(2)
        outcomes = {}

        def revoke_worker():
            try:
                barrier.wait(timeout=5)
                revoked = revoke_category_grant(
                    relationship_id=rel.pk,
                    actor=self.athlete_user,
                    category=DataAccessGrant.Category.TRAINING,
                    reason="Revocación concurrente",
                )
                outcomes["revoke"] = revoked is not None
            except Exception as exc:
                outcomes["revoke_error"] = exc
            finally:
                connections.close_all()

        def coach_write_worker():
            try:
                barrier.wait(timeout=5)
                with transaction.atomic():
                    require_athlete_access(
                        self.coach_user,
                        self.athlete,
                        DataAccessGrant.Category.TRAINING,
                        require_edit=True,
                        lock=True,
                    )
                outcomes["coach_allowed"] = True
            except PermissionDenied:
                outcomes["coach_allowed"] = False
            except Exception as exc:
                outcomes["coach_error"] = exc
            finally:
                connections.close_all()

        t1 = threading.Thread(target=revoke_worker)
        t2 = threading.Thread(target=coach_write_worker)
        t1.start()
        t2.start()
        t1.join(timeout=10)
        t2.join(timeout=10)

        self.assertNotIn("revoke_error", outcomes)
        self.assertNotIn("coach_error", outcomes)
        self.assertTrue(outcomes.get("revoke"))
        self.assertIn("coach_allowed", outcomes)
        with self.assertRaises(PermissionDenied):
            require_athlete_access(
                self.coach_user,
                self.athlete,
                DataAccessGrant.Category.TRAINING,
                require_edit=True,
            )


class CoachObservationAndAlertsTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.coach_user = User.objects.create_user("coach_obs@example.com", "Pass-12345", first_name="Carlos")
        cls.coach = CoachProfile.objects.create(user=cls.coach_user, display_name="Coach Obs")

        cls.athlete_user = User.objects.create_user("ath_obs@example.com", "Pass-12345", first_name="Lucia")
        cls.athlete = AthleteProfile.objects.create(user=cls.athlete_user)

        cls.rel = create_relationship_invitation(actor=cls.coach_user, target_email=cls.athlete_user.email)
        accept_relationship(relationship_id=cls.rel.pk, actor=cls.athlete_user)
        set_category_grant(
            relationship_id=cls.rel.pk,
            actor=cls.athlete_user,
            category=DataAccessGrant.Category.NUTRITION,
            can_view=True,
            can_edit=True,
        )

    def test_observations_respect_category_grants_and_revocation_hides_authored_notes(self):
        self.client.force_login(self.coach_user)
        # Intentar crear observación en TRAINING sin permiso falla con 403
        bad_post = self.client.post(
            reverse("coaching:athlete_detail", args=[self.athlete.pk]),
            {
                "action": "add_observation",
                "category": DataAccessGrant.Category.TRAINING,
                "title": "Sin permiso",
                "text": "No debería permitirse",
            },
        )
        self.assertEqual(bad_post.status_code, 403)

        # Crear observación en NUTRITION donde sí tiene edit -> guardada y visible
        ok_post = self.client.post(
            reverse("coaching:athlete_detail", args=[self.athlete.pk]),
            {
                "action": "add_observation",
                "category": DataAccessGrant.Category.NUTRITION,
                "title": "Ajuste proteína",
                "text": "Mantener 165 g diarios",
            },
        )
        self.assertRedirects(
            ok_post,
            f"{reverse('coaching:athlete_detail', args=[self.athlete.pk])}?tab=observations",
        )
        obs = CoachObservation.objects.get(athlete=self.athlete, title="Ajuste proteína")
        self.assertEqual(obs.author_id, self.coach_user.pk)
        self.assertIn(obs, get_visible_observations_for_viewer(self.coach_user, self.athlete))

        # Revocar NUTRITION oculta la observación al instante incluso para el propio coach autor
        revoke_category_grant(
            relationship_id=self.rel.pk,
            actor=self.athlete_user,
            category=DataAccessGrant.Category.NUTRITION,
            reason="Cierre nutricional",
        )
        self.assertEqual(get_visible_observations_for_viewer(self.coach_user, self.athlete), [])
        detail_after = self.client.get(reverse("coaching:athlete_detail", args=[self.athlete.pk]) + "?tab=observations")
        self.assertNotContains(detail_after, "Ajuste proteína")

        # El atleta sigue viendo la observación en su contexto autorizado
        self.assertIn(obs, get_visible_observations_for_viewer(self.athlete_user, self.athlete))

    def test_alerts_scoped_strictly_by_allowed_categories(self):
        from wellness.models import BodyArea, BodySide
        from wellness.services import create_discomfort_report, record_daily_checkin

        record_daily_checkin(
            actor=self.athlete_user,
            athlete_profile=self.athlete,
            sleep_hours=Decimal("4.5"),
            stress_level=5,
        )
        create_discomfort_report(
            actor=self.athlete_user,
            athlete_profile=self.athlete,
            body_area=BodyArea.LOWER_BACK,
            side=BodySide.NOT_APPLICABLE,
            intensity=7,
            description="Sobrecarga lumbar",
        )
        no_wellness_alerts = build_athlete_alerts(self.athlete, {DataAccessGrant.Category.NUTRITION})
        self.assertEqual([a for a in no_wellness_alerts if a["category"] == DataAccessGrant.Category.WELLNESS], [])

        wellness_alerts = build_athlete_alerts(self.athlete, {DataAccessGrant.Category.WELLNESS})
        codes = {a["code"] for a in wellness_alerts}
        self.assertIn("low_sleep", codes)
        self.assertIn("high_stress", codes)
        self.assertIn("high_discomfort", codes)

    def test_weekly_consolidation_panel_permissions_calculations_and_csv(self):
        from exercises.models import Exercise
        from exercises.services import seed_default_exercises_for_operator
        from measurements.models import BodyAssessment, MeasurementReading, MeasurementType
        from nutrition.services import create_nutrition_goal, record_daily_nutrition_log
        from training.services import add_exercise_to_template_session, add_session_to_template, assign_template_to_athlete, create_routine_template
        from wellness.services import record_daily_checkin

        today = timezone.localdate()
        seed_default_exercises_for_operator(self.coach_user)
        bench = Exercise.objects.filter(is_active=True).first()
        tmpl = create_routine_template(actor=self.coach_user, data={"name": "Push Test"})
        tsess = add_session_to_template(actor=self.coach_user, template=tmpl, data={"name": "Push A"})
        add_exercise_to_template_session(
            actor=self.coach_user,
            template_session=tsess,
            exercise=bench,
            sets_data=[{"set_type": "working", "target_reps_min": 8, "target_reps_max": 10}],
        )
        set_category_grant(
            relationship_id=self.rel.pk,
            actor=self.athlete_user,
            category=DataAccessGrant.Category.TRAINING,
            can_view=True,
            can_edit=True,
        )
        assign_template_to_athlete(
            actor=self.coach_user,
            template=tmpl,
            athlete_profile=self.athlete,
            starts_on=today,
        )
        weight_type = MeasurementType.objects.get(code="weight")
        assess = BodyAssessment.objects.create(
            athlete=self.athlete,
            measured_at=timezone.now(),
            recorded_by=self.athlete_user,
        )
        MeasurementReading.objects.create(
            assessment=assess,
            measurement_type=weight_type,
            value=Decimal("75.00"),
            unit="kg",
        )
        create_nutrition_goal(
            actor=self.athlete_user,
            athlete_profile=self.athlete,
            valid_from=today - timedelta(days=7),
            calories_kcal=Decimal("2300"),
            protein_g=Decimal("150"),
            carbohydrate_g=Decimal("290"),
            fat_g=Decimal("60"),
        )
        record_daily_nutrition_log(
            actor=self.athlete_user,
            athlete_profile=self.athlete,
            log_date=today,
            calories_kcal=Decimal("2280"),
            protein_g=Decimal("148"),
            carbohydrate_g=Decimal("285"),
            fat_g=Decimal("58"),
        )
        record_daily_checkin(
            actor=self.athlete_user,
            athlete_profile=self.athlete,
            sleep_hours=Decimal("7.5"),
            energy_level=4,
            stress_level=2,
        )

        # Atleta ve su consolidado completo (2.00 g/kg proteína) y puede exportar CSV
        self.client.force_login(self.athlete_user)
        ath_res = self.client.get(reverse("coaching:my_consolidation") + "?weeks=4")
        self.assertEqual(ath_res.status_code, 200)
        self.assertContains(ath_res, "75 kg")
        self.assertContains(ath_res, "2 g/kg")
        self.assertContains(ath_res, "2280")

        csv_res = self.client.get(reverse("coaching:my_consolidation") + "?weeks=4&format=csv")
        self.assertEqual(csv_res.status_code, 200)
        self.assertIn("text/csv", csv_res["Content-Type"])
        self.assertIn("Peso prom. (kg)", csv_res.content.decode("utf-8"))

        # Entrenador sin acceso a MEASUREMENTS no ve el peso en el consolidado
        set_category_grant(
            relationship_id=self.rel.pk,
            actor=self.athlete_user,
            category=DataAccessGrant.Category.NUTRITION,
            can_view=True,
            can_edit=False,
        )
        self.client.force_login(self.coach_user)
        coach_res = self.client.get(reverse("coaching:athlete_consolidation", args=[self.athlete.pk]) + "?weeks=4")
        self.assertEqual(coach_res.status_code, 200)
        self.assertContains(coach_res, "2280")
        self.assertNotContains(coach_res, "75 kg")

        # Autoentrenamiento: usuario con ambos perfiles accede a su propio consolidado en vista entrenador
        CoachProfile.objects.create(user=self.athlete_user, display_name="Auto Coach")
        self.client.force_login(self.athlete_user)
        self_res = self.client.get(reverse("coaching:athlete_consolidation", args=[self.athlete.pk]) + "?weeks=4")
        self.assertEqual(self_res.status_code, 200)
        self.assertContains(self_res, "75 kg")

    def test_macrocycle_weekly_review_cardio_consolidation_and_athlete_today_mode(self):
        from training.models import MacrocycleBlock
        from wellness.models import DailyCheckIn
        from .models import WeeklyCoachReview

        today = timezone.localdate()
        week_monday = today - timedelta(days=today.weekday())
        CoachProfile.objects.create(user=self.athlete_user, display_name="Auto Coach")

        self.client.force_login(self.athlete_user)
        url = reverse("coaching:athlete_consolidation", args=[self.athlete.pk])

        # Crear y validar bloque de macrociclo
        add_blk = self.client.post(
            url,
            {
                "action": "add_macrocycle_block",
                "weeks": "4",
                "title": "Definición Inicial",
                "phase_type": MacrocycleBlock.PhaseType.DEFINITION,
                "starts_on": today.isoformat(),
                "ends_on": (today + timedelta(days=28)).isoformat(),
                "target_calories_kcal": "2300",
                "priority_focus": "Pecho superior + deltoide posterior",
            },
        )
        self.assertEqual(add_blk.status_code, 302)
        blk = MacrocycleBlock.objects.get(athlete=self.athlete, deleted_at__isnull=True)
        self.assertEqual(blk.title, "Definición Inicial")

        # Guardar revisión semanal del entrenador
        rev_res = self.client.post(
            url,
            {
                "action": "save_weekly_review",
                "weeks": "4",
                "week_start": week_monday.isoformat(),
                "decision_notes": "Mantener 2300 kcal y mantener RIR 2",
                "calorie_adjustment_kcal": "-100",
                "cardio_target_minutes": "160",
            },
        )
        self.assertEqual(rev_res.status_code, 302)
        review = WeeklyCoachReview.objects.get(athlete=self.athlete, week_start=week_monday)
        self.assertEqual(review.calorie_adjustment_kcal, -100)

        # Modo HOY en dashboard:athlete registra peso rápido, cardio/hábitos y muestra directriz semanal
        w_res = self.client.post(
            reverse("dashboard:athlete"),
            {"action": "quick_weight", "weight_kg": "74.2"},
        )
        self.assertRedirects(w_res, reverse("dashboard:athlete"))

        h_res = self.client.post(
            reverse("dashboard:athlete"),
            {
                "action": "quick_habits",
                "cardio_minutes": "40",
                "cardio_modality": "Cinta inclinada",
                "steps_count": "9500",
                "sleep_hours": "7.5",
            },
        )
        self.assertRedirects(h_res, reverse("dashboard:athlete"))

        ci = DailyCheckIn.objects.get(athlete=self.athlete, date=today)
        self.assertEqual(ci.cardio_minutes, 40)
        self.assertEqual(ci.steps_count, 9500)

        home_res = self.client.get(reverse("dashboard:athlete"))
        self.assertEqual(home_res.status_code, 200)
        self.assertContains(home_res, "MODO HOY")
        self.assertContains(home_res, "Mantener 2300 kcal y mantener RIR 2")

        # Consolidado suma el cardio de la semana y muestra el bloque + revisión
        cons_res = self.client.get(url + "?weeks=4")
        self.assertEqual(cons_res.status_code, 200)
        self.assertContains(cons_res, "Definición Inicial")
        self.assertContains(cons_res, "40")

        # Borrado lógico del bloque de macrociclo
        del_res = self.client.post(
            url,
            {"action": "delete_macrocycle_block", "block_id": str(blk.pk), "weeks": "4"},
        )
        self.assertEqual(del_res.status_code, 302)
        blk.refresh_from_db()
        self.assertIsNotNone(blk.deleted_at)
