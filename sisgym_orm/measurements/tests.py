from datetime import datetime, timedelta
from decimal import Decimal
from pathlib import Path
import struct
import tempfile

from django.core.exceptions import PermissionDenied, ValidationError
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import IntegrityError, transaction
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from accounts.models import AthleteProfile, CoachProfile, User
from coaching.models import DataAccessGrant
from coaching.services import (
    accept_relationship,
    create_relationship_invitation,
    end_relationship,
    revoke_category_grant,
    set_category_grant,
)

from .models import (
    BodyAssessment,
    MeasurementReading,
    MeasurementSide,
    MeasurementSource,
    MeasurementType,
    MeasurementUnit,
    PhotoView,
    ProgressPhoto,
)
from .services import (
    add_measurement_reading,
    build_assessment_grouped_readings,
    build_athlete_measurements_overview,
    build_svg_trend_chart,
    create_body_assessment,
    delete_progress_photo,
    upload_progress_photo,
)


class MeasurementModuleTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.coach_user = User.objects.create_user("coach@example.com", "Pass-12345", first_name="Carlos")
        cls.coach = CoachProfile.objects.create(user=cls.coach_user, display_name="Coach Carlos")

        cls.other_coach_user = User.objects.create_user("othercoach@example.com", "Pass-12345", first_name="Pedro")
        cls.other_coach = CoachProfile.objects.create(user=cls.other_coach_user, display_name="Coach Pedro")

        cls.athlete_user = User.objects.create_user("athlete@example.com", "Pass-12345", first_name="Lucia")
        cls.athlete = AthleteProfile.objects.create(user=cls.athlete_user)

    def test_initial_measurement_catalog_seeded_with_units_and_side_rules(self):
        expected_specs = {
            "weight": (MeasurementUnit.KG, False),
            "height": (MeasurementUnit.CM, False),
            "waist_circumference": (MeasurementUnit.CM, False),
            "hip_circumference": (MeasurementUnit.CM, False),
            "chest_circumference": (MeasurementUnit.CM, False),
            "arm_circumference": (MeasurementUnit.CM, True),
            "thigh_circumference": (MeasurementUnit.CM, True),
            "calf_circumference": (MeasurementUnit.CM, True),
            "triceps_skinfold": (MeasurementUnit.MM, True),
            "subscapular_skinfold": (MeasurementUnit.MM, True),
            "abdominal_skinfold": (MeasurementUnit.MM, True),
        }
        types_by_code = {mt.code: mt for mt in MeasurementType.objects.all()}
        self.assertEqual(len(expected_specs), 11)
        for code, (unit, supports_side) in expected_specs.items():
            self.assertIn(code, types_by_code)
            mt = types_by_code[code]
            self.assertEqual(mt.canonical_unit, unit)
            self.assertEqual(mt.supports_side, supports_side)
            self.assertTrue(mt.is_active)

    def test_athlete_assessment_repeated_readings_preserve_raw_values_and_compute_mean_median(self):
        self.client.force_login(self.athlete_user)

        # Crear evaluación vía formulario rápido en my_measurements
        create_res = self.client.post(
            reverse("measurements:my_measurements"),
            {
                "measured_at": "2026-11-16T08:30",
                "protocol": "ISAK Nivel 1",
                "instrument": "Plicómetro Harpenden + Cinta Lufkin",
                "conditions": "Ayunas",
                "weight_kg": "78.4",
                "waist_cm": "81.0",
                "arm_right_cm": "36.5",
                "triceps_skinfold_mm": "11.2",
                "skinfold_side": MeasurementSide.RIGHT,
            },
        )
        assessment = BodyAssessment.objects.get(athlete=self.athlete, protocol="ISAK Nivel 1")
        self.assertRedirects(create_res, reverse("measurements:assessment_detail", args=[assessment.pk]))
        self.assertEqual(assessment.source, MeasurementSource.ATHLETE_MANUAL)
        self.assertEqual(assessment.readings.count(), 4)

        triceps_type = MeasurementType.objects.get(code="triceps_skinfold")
        # Agregar tomas #2 y #3 repetidas sobre el mismo sitio/lado dejando repetition_index vacío (auto-incremento)
        for raw_val in ("11.8", "11.4"):
            add_res = self.client.post(
                reverse("measurements:assessment_detail", args=[assessment.pk]),
                {
                    "measurement_type": str(triceps_type.pk),
                    "value": raw_val,
                    "side": MeasurementSide.RIGHT,
                    "notes": "Toma repetida",
                },
            )
            self.assertRedirects(add_res, reverse("measurements:assessment_detail", args=[assessment.pk]))

        triceps_readings = list(
            assessment.readings.filter(measurement_type=triceps_type, side=MeasurementSide.RIGHT).order_by(
                "repetition_index"
            )
        )
        self.assertEqual(len(triceps_readings), 3)
        self.assertEqual([r.repetition_index for r in triceps_readings], [1, 2, 3])
        self.assertEqual(
            [r.value for r in triceps_readings],
            [Decimal("11.200"), Decimal("11.800"), Decimal("11.400")],
        )

        # Verificar media (11.47) y mediana (11.40) sin sobrescribir las lecturas directas
        groups = build_assessment_grouped_readings(assessment)
        triceps_grp = next(g for g in groups if g["measurement_type"].code == "triceps_skinfold")
        self.assertEqual(triceps_grp["readings_count"], 3)
        self.assertEqual(triceps_grp["mean_value"], Decimal("11.47"))
        self.assertEqual(triceps_grp["median_value"], Decimal("11.40"))
        self.assertEqual(triceps_grp["representative_value"], Decimal("11.40"))

        # Verificar caso de 2 tomas -> representative_value usa promedio
        waist_type = MeasurementType.objects.get(code="waist_circumference")
        add_measurement_reading(
            actor=self.athlete_user,
            assessment=assessment,
            measurement_type=waist_type,
            value=Decimal("81.5"),
        )
        groups_after = build_assessment_grouped_readings(assessment)
        waist_grp = next(g for g in groups_after if g["measurement_type"].code == "waist_circumference")
        self.assertEqual(waist_grp["readings_count"], 2)
        self.assertEqual(waist_grp["mean_value"], Decimal("81.25"))
        self.assertEqual(waist_grp["representative_value"], Decimal("81.25"))

    def test_domain_and_database_constraints_reject_invalid_values_units_sides_and_duplicates(self):
        weight_type = MeasurementType.objects.get(code="weight")
        arm_type = MeasurementType.objects.get(code="arm_circumference")
        assessment = create_body_assessment(actor=self.athlete_user, athlete_profile=self.athlete, protocol="Control")

        # 1. Valores <= 0 rechazados en servicio y BD
        for bad_val in (Decimal("0"), Decimal("-5.5")):
            with self.assertRaises(ValidationError):
                add_measurement_reading(
                    actor=self.athlete_user,
                    assessment=assessment,
                    measurement_type=weight_type,
                    value=bad_val,
                )
            with self.assertRaises(IntegrityError):
                with transaction.atomic():
                    MeasurementReading.objects.create(
                        assessment=assessment,
                        measurement_type=weight_type,
                        value=bad_val,
                        unit=MeasurementUnit.KG,
                    )

        # 2. Unidad incompatible con canonical_unit rechazada
        with self.assertRaises(ValidationError):
            add_measurement_reading(
                actor=self.athlete_user,
                assessment=assessment,
                measurement_type=weight_type,
                value=Decimal("78"),
                unit=MeasurementUnit.CM,
            )

        # 3. Lateralidad en tipo que no admite lado (supports_side=False) rechazada
        with self.assertRaises(ValidationError):
            add_measurement_reading(
                actor=self.athlete_user,
                assessment=assessment,
                measurement_type=weight_type,
                value=Decimal("78"),
                side=MeasurementSide.LEFT,
            )

        # 4. Toma duplicada (assessment, measurement_type, side, repetition_index) rechazada en servicio y BD
        add_measurement_reading(
            actor=self.athlete_user,
            assessment=assessment,
            measurement_type=arm_type,
            value=Decimal("35.0"),
            side=MeasurementSide.LEFT,
            repetition_index=1,
        )
        with self.assertRaises(ValidationError):
            add_measurement_reading(
                actor=self.athlete_user,
                assessment=assessment,
                measurement_type=arm_type,
                value=Decimal("35.2"),
                side=MeasurementSide.LEFT,
                repetition_index=1,
            )
        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                MeasurementReading.objects.create(
                    assessment=assessment,
                    measurement_type=arm_type,
                    value=Decimal("35.2"),
                    unit=MeasurementUnit.CM,
                    side=MeasurementSide.LEFT,
                    repetition_index=1,
                )

    def test_evolution_keeps_protocols_and_sides_strictly_isolated(self):
        weight_type = MeasurementType.objects.get(code="weight")
        arm_type = MeasurementType.objects.get(code="arm_circumference")
        base_dt = timezone.now() - timedelta(days=20)

        create_body_assessment(
            actor=self.athlete_user,
            athlete_profile=self.athlete,
            measured_at=base_dt,
            protocol="Ayunas báscula A",
            readings_data=[
                {"measurement_type": weight_type, "value": Decimal("80.0")},
                {"measurement_type": arm_type, "value": Decimal("36.0"), "side": MeasurementSide.RIGHT},
                {"measurement_type": arm_type, "value": Decimal("35.5"), "side": MeasurementSide.LEFT},
            ],
        )
        create_body_assessment(
            actor=self.athlete_user,
            athlete_profile=self.athlete,
            measured_at=base_dt + timedelta(days=10),
            protocol="Ayunas báscula A",
            readings_data=[
                {"measurement_type": weight_type, "value": Decimal("78.5")},
                {"measurement_type": arm_type, "value": Decimal("36.4"), "side": MeasurementSide.RIGHT},
            ],
        )
        # Evaluación bajo otro protocolo distinto -> no debe mezclarse en delta con "Ayunas báscula A"
        create_body_assessment(
            actor=self.athlete_user,
            athlete_profile=self.athlete,
            measured_at=base_dt + timedelta(days=15),
            protocol="Tarde báscula gimnasio",
            readings_data=[
                {"measurement_type": weight_type, "value": Decimal("80.2")},
            ],
        )

        overview = build_athlete_measurements_overview(self.athlete)
        evo = overview["site_evolution"]

        weight_fasting = next(r for r in evo if r["measurement_type"].code == "weight" and r["protocol"] == "Ayunas báscula A")
        weight_gym = next(r for r in evo if r["measurement_type"].code == "weight" and r["protocol"] == "Tarde báscula gimnasio")
        self.assertEqual(weight_fasting["points_count"], 2)
        self.assertEqual(weight_fasting["delta"], Decimal("-1.50"))
        self.assertEqual(weight_gym["points_count"], 1)
        self.assertIsNone(weight_gym["delta"])

        arm_right = next(r for r in evo if r["measurement_type"].code == "arm_circumference" and r["side"] == MeasurementSide.RIGHT)
        arm_left = next(r for r in evo if r["measurement_type"].code == "arm_circumference" and r["side"] == MeasurementSide.LEFT)
        self.assertEqual(arm_right["delta"], Decimal("0.40"))
        self.assertIsNone(arm_left["delta"])

    def test_coach_authorization_grant_levels_revocation_and_termination_for_measurements(self):
        rel = create_relationship_invitation(actor=self.coach_user, target_email=self.athlete_user.email)
        accept_relationship(relationship_id=rel.pk, actor=self.athlete_user)

        # Atleta crea evaluación previa
        weight_type = MeasurementType.objects.get(code="weight")
        athlete_assess = create_body_assessment(
            actor=self.athlete_user,
            athlete_profile=self.athlete,
            protocol="Matinal",
            readings_data=[{"measurement_type": weight_type, "value": Decimal("75.0")}],
        )

        # 1. Con permiso solo en TRAINING (edit) pero SIN MEASUREMENTS -> 403 en mediciones
        set_category_grant(
            relationship_id=rel.pk,
            actor=self.athlete_user,
            category=DataAccessGrant.Category.TRAINING,
            can_view=True,
            can_edit=True,
        )
        self.client.force_login(self.coach_user)
        self.assertEqual(
            self.client.get(reverse("measurements:athlete_measurements", args=[self.athlete.pk])).status_code,
            403,
        )
        self.assertEqual(
            self.client.get(reverse("measurements:assessment_detail", args=[athlete_assess.pk])).status_code,
            403,
        )

        # 2. Otorgar MEASUREMENTS en Solo lectura (view) -> GET 200, POST 403
        set_category_grant(
            relationship_id=rel.pk,
            actor=self.athlete_user,
            category=DataAccessGrant.Category.MEASUREMENTS,
            can_view=True,
            can_edit=False,
        )
        list_res = self.client.get(reverse("measurements:coach_list"))
        self.assertContains(list_res, "Solo lectura")
        detail_tab = self.client.get(reverse("coaching:athlete_detail", args=[self.athlete.pk]) + "?tab=measurements")
        self.assertContains(detail_tab, "75 kg")
        self.assertEqual(
            self.client.get(reverse("measurements:athlete_measurements", args=[self.athlete.pk])).status_code,
            200,
        )
        self.assertEqual(
            self.client.post(
                reverse("measurements:athlete_measurements", args=[self.athlete.pk]),
                {"protocol": "Intento no autorizado", "weight_kg": "74.5"},
            ).status_code,
            403,
        )
        self.assertEqual(
            self.client.post(
                reverse("measurements:assessment_detail", args=[athlete_assess.pk]),
                {"measurement_type": str(weight_type.pk), "value": "74.5", "side": MeasurementSide.NOT_APPLICABLE},
            ).status_code,
            403,
        )

        # 3. Otorgar MEASUREMENTS en Lectura y edición (edit) -> crea evaluación y lectura como COACH_MANUAL
        set_category_grant(
            relationship_id=rel.pk,
            actor=self.athlete_user,
            category=DataAccessGrant.Category.MEASUREMENTS,
            can_view=True,
            can_edit=True,
        )
        coach_create_res = self.client.post(
            reverse("measurements:athlete_measurements", args=[self.athlete.pk]),
            {
                "measured_at": "2026-11-16T10:00",
                "protocol": "Evaluación presencial",
                "instrument": "Báscula clínica",
                "weight_kg": "74.8",
            },
        )
        coach_assess = BodyAssessment.objects.get(athlete=self.athlete, protocol="Evaluación presencial")
        self.assertRedirects(coach_create_res, reverse("measurements:assessment_detail", args=[coach_assess.pk]))
        self.assertEqual(coach_assess.recorded_by_id, self.coach_user.pk)
        self.assertEqual(coach_assess.source, MeasurementSource.COACH_MANUAL)

        # Otro entrenador ajeno nunca tiene acceso
        self.client.force_login(self.other_coach_user)
        self.assertEqual(
            self.client.get(reverse("measurements:athlete_measurements", args=[self.athlete.pk])).status_code,
            403,
        )

        # 4. Al revocar el grant MEASUREMENTS, incluso el entrenador autor (recorded_by) pierde acceso inmediato
        revoke_category_grant(
            relationship_id=rel.pk,
            actor=self.athlete_user,
            category=DataAccessGrant.Category.MEASUREMENTS,
            reason="Fin de control antropométrico",
        )
        self.client.force_login(self.coach_user)
        self.assertEqual(
            self.client.get(reverse("measurements:athlete_measurements", args=[self.athlete.pk])).status_code,
            403,
        )
        self.assertEqual(
            self.client.get(reverse("measurements:assessment_detail", args=[coach_assess.pk])).status_code,
            403,
        )
        with self.assertRaises(PermissionDenied):
            add_measurement_reading(
                actor=self.coach_user,
                assessment=coach_assess,
                measurement_type=weight_type,
                value=Decimal("74.6"),
            )

        # 5. Reotorgar y finalizar vínculo -> también bloquea inmediatamente pero conserva el registro para el atleta
        set_category_grant(
            relationship_id=rel.pk,
            actor=self.athlete_user,
            category=DataAccessGrant.Category.MEASUREMENTS,
            can_view=True,
            can_edit=True,
        )
        end_relationship(relationship_id=rel.pk, actor=self.athlete_user, reason="Cierre de proceso")
        self.assertEqual(
            self.client.get(reverse("measurements:athlete_measurements", args=[self.athlete.pk])).status_code,
            403,
        )
        self.client.force_login(self.athlete_user)
        athlete_res = self.client.get(reverse("measurements:my_measurements"))
        self.assertEqual(athlete_res.status_code, 200)
        self.assertContains(athlete_res, "Evaluación presencial")

    def test_private_progress_photos_strip_exif_enforce_permissions_and_delete_cleanly(self):
        # Construir JPEG mínimo con segmento APP1 EXIF que debe eliminarse al guardar
        exif_payload = b"Exif\x00\x00CAMERA_GPS_SECRET"
        app1_segment = b"\xff\xe1" + struct.pack(">H", len(exif_payload) + 2) + exif_payload
        fake_jpeg_with_exif = b"\xff\xd8" + app1_segment + b"\xff\xda\x00\x08\x01\x01\x00\x00?\x00IMAGEBODY\xff\xd9"

        # Construir PNG mínimo con chunk tEXt que debe eliminarse al guardar
        png_ihdr_data = b"\x00\x00\x00\x01\x00\x00\x00\x01\x08\x02\x00\x00\x00"
        png_ihdr = struct.pack(">I", len(png_ihdr_data)) + b"IHDR" + png_ihdr_data + b"\x00\x00\x00\x00"
        png_text_data = b"Author\x00SecretLocation"
        png_text = struct.pack(">I", len(png_text_data)) + b"tEXt" + png_text_data + b"\x00\x00\x00\x00"
        png_iend = struct.pack(">I", 0) + b"IEND" + b"\x00\x00\x00\x00"
        fake_png_with_text = b"\x89PNG\r\n\x1a\n" + png_ihdr + png_text + png_iend

        rel = create_relationship_invitation(actor=self.coach_user, target_email=self.athlete_user.email)
        accept_relationship(relationship_id=rel.pk, actor=self.athlete_user)

        with tempfile.TemporaryDirectory() as tmp_dir, override_settings(PRIVATE_MEDIA_ROOT=tmp_dir):
            # Rechazar magic bytes inválidos
            with self.assertRaises(ValidationError):
                upload_progress_photo(
                    actor=self.athlete_user,
                    athlete_profile=self.athlete,
                    uploaded_file=SimpleUploadedFile("bad.jpg", b"NOT_AN_IMAGE", content_type="image/jpeg"),
                )

            photo_jpg = upload_progress_photo(
                actor=self.athlete_user,
                athlete_profile=self.athlete,
                uploaded_file=SimpleUploadedFile("front.jpg", fake_jpeg_with_exif, content_type="image/jpeg"),
                view=PhotoView.FRONT,
                notes="Toma 1",
            )
            photo_png = upload_progress_photo(
                actor=self.athlete_user,
                athlete_profile=self.athlete,
                uploaded_file=SimpleUploadedFile("front2.png", fake_png_with_text, content_type="image/png"),
                view=PhotoView.FRONT,
                notes="Toma 2",
            )

            stored_jpg = (Path(tmp_dir) / photo_jpg.relative_path).read_bytes()
            stored_png = (Path(tmp_dir) / photo_png.relative_path).read_bytes()
            self.assertNotIn(b"CAMERA_GPS_SECRET", stored_jpg)
            self.assertNotIn(b"SecretLocation", stored_png)

            # Atleta ve fotos, comparador y sirve privado con Cache-Control no-store
            self.client.force_login(self.athlete_user)
            my_photos_res = self.client.get(reverse("measurements:my_photos"))
            self.assertContains(my_photos_res, "Comparador visual Antes vs. Después")
            serve_ath = self.client.get(reverse("measurements:serve_photo", args=[photo_jpg.pk]))
            self.assertEqual(serve_ath.status_code, 200)
            self.assertIn("no-store", serve_ath["Cache-Control"])

            # Coach SIN permiso PHOTOS recibe 403 en galería y archivo
            self.client.force_login(self.coach_user)
            self.assertEqual(self.client.get(reverse("measurements:serve_photo", args=[photo_jpg.pk])).status_code, 403)
            self.assertEqual(self.client.get(reverse("measurements:athlete_photos", args=[self.athlete.pk])).status_code, 403)

            # Con permiso PHOTOS view: puede ver archivo y galería, no subir/borrar
            set_category_grant(
                relationship_id=rel.pk,
                actor=self.athlete_user,
                category=DataAccessGrant.Category.PHOTOS,
                can_view=True,
                can_edit=False,
            )
            self.assertEqual(self.client.get(reverse("measurements:serve_photo", args=[photo_jpg.pk])).status_code, 200)
            self.assertEqual(
                self.client.post(reverse("measurements:delete_photo", args=[photo_jpg.pk])).status_code,
                403,
            )

            # Revocar PHOTOS bloquea de inmediato
            revoke_category_grant(
                relationship_id=rel.pk,
                actor=self.athlete_user,
                category=DataAccessGrant.Category.PHOTOS,
            )
            self.assertEqual(self.client.get(reverse("measurements:serve_photo", args=[photo_jpg.pk])).status_code, 403)

            # Atleta elimina explícitamente la foto: borra DB y archivo en disco
            self.client.force_login(self.athlete_user)
            abs_jpg = Path(tmp_dir) / photo_jpg.relative_path
            self.assertTrue(abs_jpg.is_file())
            del_res = self.client.post(reverse("measurements:delete_photo", args=[photo_jpg.pk]))
            self.assertRedirects(del_res, reverse("measurements:my_photos"))
            self.assertFalse(ProgressPhoto.objects.filter(pk=photo_jpg.pk).exists())
            self.assertFalse(abs_jpg.exists())
            delete_progress_photo(actor=self.athlete_user, photo=photo_png)

    def test_svg_trend_chart_generation(self):
        empty_chart = build_svg_trend_chart([("10/11", Decimal("75"))], unit="kg")
        self.assertIsNone(empty_chart)
        chart = build_svg_trend_chart([("10/11", Decimal("75.0")), ("17/11", Decimal("76.2"))], unit="kg")
        self.assertIsNotNone(chart)
        self.assertEqual(chart["points_count"], 2)
        self.assertTrue(chart["polyline_points"])
