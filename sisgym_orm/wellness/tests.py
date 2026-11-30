from datetime import date
from decimal import Decimal

from django.core.exceptions import PermissionDenied, ValidationError
from django.db import IntegrityError, transaction
from django.test import TestCase
from django.urls import reverse

from accounts.models import AthleteProfile, CoachProfile, User
from coaching.models import DataAccessGrant
from coaching.services import (
    accept_relationship,
    create_relationship_invitation,
    end_relationship,
    revoke_category_grant,
    set_category_grant,
)
from workouts.models import WorkoutSession
from workouts.services import start_workout_session

from .models import BodyArea, BodySide, DailyCheckIn, DiscomfortReport, WellnessSource
from .services import (
    build_athlete_wellness_overview,
    create_discomfort_report,
    record_daily_checkin,
)


class WellnessModuleTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.coach_user = User.objects.create_user("coach@example.com", "Pass-12345", first_name="Carlos")
        cls.coach = CoachProfile.objects.create(user=cls.coach_user, display_name="Coach Carlos")

        cls.other_coach_user = User.objects.create_user("other@example.com", "Pass-12345", first_name="Pedro")
        cls.other_coach = CoachProfile.objects.create(user=cls.other_coach_user, display_name="Coach Pedro")

        cls.athlete_user = User.objects.create_user("athlete@example.com", "Pass-12345", first_name="Lucia")
        cls.athlete = AthleteProfile.objects.create(user=cls.athlete_user)

        cls.other_athlete_user = User.objects.create_user("otherath@example.com", "Pass-12345", first_name="Sofia")
        cls.other_athlete = AthleteProfile.objects.create(user=cls.other_athlete_user)

    def test_daily_checkin_bounds_null_preservation_and_upsert(self):
        ci = record_daily_checkin(
            actor=self.athlete_user,
            athlete_profile=self.athlete,
            checkin_date=date(2026, 11, 16),
            sleep_hours=Decimal("7.50"),
            sleep_quality=4,
            notes="Buen descanso",
        )
        self.assertEqual(ci.sleep_hours, Decimal("7.50"))
        self.assertEqual(ci.sleep_quality, 4)
        self.assertIsNone(ci.energy_level)
        self.assertIsNone(ci.stress_level)
        self.assertEqual(ci.source, WellnessSource.ATHLETE_MANUAL)

        # Actualizar mismo día mantiene una única fila por (athlete, date)
        ci_updated = record_daily_checkin(
            actor=self.athlete_user,
            athlete_profile=self.athlete,
            checkin_date=date(2026, 11, 16),
            sleep_hours=Decimal("8.00"),
            sleep_quality=5,
            energy_level=4,
        )
        self.assertEqual(ci_updated.pk, ci.pk)
        self.assertEqual(DailyCheckIn.objects.filter(athlete=self.athlete, date=date(2026, 11, 16)).count(), 1)

        with self.assertRaises(ValidationError):
            record_daily_checkin(
                actor=self.athlete_user,
                athlete_profile=self.athlete,
                sleep_hours=Decimal("25.0"),
            )
        with self.assertRaises(ValidationError):
            record_daily_checkin(
                actor=self.athlete_user,
                athlete_profile=self.athlete,
                stress_level=6,
            )

        with transaction.atomic():
            with self.assertRaises(IntegrityError):
                DailyCheckIn.objects.create(
                    athlete=self.athlete,
                    date=date(2026, 11, 17),
                    sleep_quality=9,
                    recorded_by=self.athlete_user,
                )

    def test_discomfort_report_validates_intensity_and_same_athlete_session(self):
        own_ws = start_workout_session(actor=self.athlete_user, athlete_profile=self.athlete, title="Torso")
        foreign_ws = start_workout_session(
            actor=self.other_athlete_user, athlete_profile=self.other_athlete, title="Pierna ajena"
        )

        with self.assertRaises(ValidationError):
            create_discomfort_report(
                actor=self.athlete_user,
                athlete_profile=self.athlete,
                body_area=BodyArea.KNEE,
                side=BodySide.LEFT,
                intensity=11,
                description="Molestia inválida",
            )

        with self.assertRaises(ValidationError):
            create_discomfort_report(
                actor=self.athlete_user,
                athlete_profile=self.athlete,
                body_area=BodyArea.SHOULDER,
                side=BodySide.RIGHT,
                intensity=4,
                description="No debe enlazar sesión de otro atleta",
                workout_session=foreign_ws,
            )

        rep = create_discomfort_report(
            actor=self.athlete_user,
            athlete_profile=self.athlete,
            body_area=BodyArea.SHOULDER,
            side=BodySide.RIGHT,
            intensity=4,
            description="Cargado en press inclinado",
            workout_session=own_ws,
        )
        self.assertEqual(rep.workout_session_id, own_ws.pk)
        overview = build_athlete_wellness_overview(self.athlete)
        self.assertEqual(overview["recent_discomfort_count"], 1)

    def test_wellness_authorization_revocation_and_relationship_end(self):
        rel = create_relationship_invitation(actor=self.coach_user, target_email=self.athlete_user.email)
        accept_relationship(relationship_id=rel.pk, actor=self.athlete_user)

        self.client.force_login(self.coach_user)
        self.assertEqual(self.client.get(reverse("wellness:athlete_wellness", args=[self.athlete.pk])).status_code, 403)

        # Solo lectura: GET 200, POST 403
        set_category_grant(
            relationship_id=rel.pk,
            actor=self.athlete_user,
            category=DataAccessGrant.Category.WELLNESS,
            can_view=True,
            can_edit=False,
        )
        self.assertEqual(self.client.get(reverse("wellness:athlete_wellness", args=[self.athlete.pk])).status_code, 200)
        self.assertEqual(
            self.client.post(
                reverse("wellness:athlete_wellness", args=[self.athlete.pk]),
                {"action": "record_checkin", "date": "2026-11-16", "sleep_hours": "7.0"},
            ).status_code,
            403,
        )

        # Lectura y edición: coach registra como COACH_MANUAL
        set_category_grant(
            relationship_id=rel.pk,
            actor=self.athlete_user,
            category=DataAccessGrant.Category.WELLNESS,
            can_view=True,
            can_edit=True,
        )
        post_res = self.client.post(
            reverse("wellness:athlete_wellness", args=[self.athlete.pk]),
            {
                "action": "record_checkin",
                "date": "2026-11-16",
                "sleep_hours": "7.5",
                "energy_level": "4",
                "notes": "Seguimiento coach",
            },
        )
        self.assertRedirects(post_res, reverse("wellness:athlete_wellness", args=[self.athlete.pk]))
        ci = DailyCheckIn.objects.get(athlete=self.athlete, date=date(2026, 11, 16))
        self.assertEqual(ci.source, WellnessSource.COACH_MANUAL)
        self.assertEqual(ci.recorded_by_id, self.coach_user.pk)

        # Otro coach siempre 403
        self.client.force_login(self.other_coach_user)
        self.assertEqual(self.client.get(reverse("wellness:athlete_wellness", args=[self.athlete.pk])).status_code, 403)

        # Revocar WELLNESS -> coach autor pierde acceso inmediato
        revoke_category_grant(
            relationship_id=rel.pk,
            actor=self.athlete_user,
            category=DataAccessGrant.Category.WELLNESS,
            reason="Privacidad",
        )
        self.client.force_login(self.coach_user)
        self.assertEqual(self.client.get(reverse("wellness:athlete_wellness", args=[self.athlete.pk])).status_code, 403)
        with self.assertRaises(PermissionDenied):
            record_daily_checkin(
                actor=self.coach_user,
                athlete_profile=self.athlete,
                checkin_date=date(2026, 11, 17),
                energy_level=3,
            )

        # Finalizar vínculo -> bloquea coach, atleta mantiene historial
        set_category_grant(
            relationship_id=rel.pk,
            actor=self.athlete_user,
            category=DataAccessGrant.Category.WELLNESS,
            can_view=True,
            can_edit=True,
        )
        end_relationship(relationship_id=rel.pk, actor=self.athlete_user, reason="Cierre")
        self.assertEqual(self.client.get(reverse("wellness:athlete_wellness", args=[self.athlete.pk])).status_code, 403)

        self.client.force_login(self.athlete_user)
        ath_res = self.client.get(reverse("wellness:my_wellness") + "?date=2026-11-16")
        self.assertContains(ath_res, "Seguimiento coach")
        self.assertContains(ath_res, "fitia-week-strip")
        self.assertContains(ath_res, "scale-pill-btn")
        self.assertNotContains(ath_res, "(NULL)")
