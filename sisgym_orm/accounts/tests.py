from datetime import date, datetime, timezone as dt_timezone
from unittest.mock import patch
from urllib.parse import parse_qs, urlparse
from zoneinfo import ZoneInfo

from django.contrib.auth import authenticate
from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.db.models.deletion import ProtectedError
from django.test import Client, TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from .forms import AdminUserCreationForm
from .models import AthleteProfile, CoachProfile, User


class UserTests(TestCase):
    def test_email_login_and_normalization(self):
        user = User.objects.create_user("  Athlete@Example.COM  ", "A-secure-password-42")
        self.assertEqual(user.email, "athlete@example.com")
        self.assertTrue(user.check_password("A-secure-password-42"))
        self.assertEqual(authenticate(username=" ATHLETE@EXAMPLE.COM ", password="A-secure-password-42"), user)

    def test_duplicate_email_is_rejected_by_database(self):
        User.objects.create_user("athlete@example.com")
        with self.assertRaises(IntegrityError), transaction.atomic():
            User.objects.bulk_create([User(email="ATHLETE@example.com")])

    def test_noncanonical_email_cannot_bypass_save(self):
        user = User.objects.create_user("athlete@example.com")
        with self.assertRaises(IntegrityError), transaction.atomic():
            User.objects.filter(pk=user.pk).update(email=" another@example.com ")

    def test_missing_or_invalid_email(self):
        with self.assertRaises(ValueError):
            User.objects.create_user(" ")
        with self.assertRaises(ValidationError):
            User.objects.create_user("invalid")

    def test_timezone_validation(self):
        with self.assertRaises(ValidationError):
            User.objects.create_user("athlete@example.com", timezone="Invalid/Zone")

    def test_user_can_have_both_profiles_and_optional_dates_stay_null(self):
        user = User.objects.create_user("both@example.com")
        CoachProfile.objects.create(user=user, display_name="Entrenador")
        profile = AthleteProfile.objects.create(user=user)
        profile.refresh_from_db()
        self.assertIsNone(profile.birth_date)
        self.assertIsNone(profile.training_started_on)
        self.assertEqual(user.coach_profile.user_id, profile.user_id)
        self.assertTrue(timezone.is_aware(user.created_at))

    def test_profile_protects_user_from_accidental_deletion(self):
        user = User.objects.create_user("athlete@example.com")
        AthleteProfile.objects.create(user=user)
        with self.assertRaises(ProtectedError):
            user.delete()

    def test_superuser_flags(self):
        user = User.objects.create_superuser("admin@example.com", "A-secure-password-42")
        self.assertTrue(user.is_staff and user.is_superuser and user.is_active)
        for flag in ("is_staff", "is_superuser", "is_active"):
            with self.assertRaises(ValueError):
                User.objects.create_superuser("another@example.com", **{flag: False})

    def test_admin_creation_form_hashes_password_and_normalizes_email(self):
        form = AdminUserCreationForm(data={
            "email": "New@Example.COM", "timezone": "America/Santiago",
            "password1": "A-secure-password-42", "password2": "A-secure-password-42",
        })
        self.assertTrue(form.is_valid(), form.errors)
        user = form.save()
        self.assertEqual(user.email, "new@example.com")
        self.assertTrue(user.check_password("A-secure-password-42"))


class AuthenticationTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.user = User.objects.create_user("athlete@example.com", "A-secure-password-42")
        AthleteProfile.objects.create(user=cls.user)

    def test_login_logout_and_session_invalidation(self):
        response = self.client.post(reverse("accounts:login"), {"username": " ATHLETE@EXAMPLE.COM ", "password": "A-secure-password-42"})
        self.assertRedirects(response, reverse("dashboard:home"), fetch_redirect_response=False)
        self.assertEqual(self.client.get(reverse("dashboard:athlete")).status_code, 200)
        self.assertEqual(self.client.get(reverse("accounts:logout")).status_code, 405)
        self.assertRedirects(self.client.post(reverse("accounts:logout")), reverse("accounts:login"))
        self.assertNotIn("_auth_user_id", self.client.session)
        self.assertEqual(self.client.get(reverse("dashboard:athlete")).status_code, 302)

    def test_invalid_and_inactive_login(self):
        for active, password in [(True, "incorrect"), (False, "A-secure-password-42")]:
            self.user.is_active = active
            self.user.save()
            response = self.client.post(reverse("accounts:login"), {"username": self.user.email, "password": password})
            self.assertContains(response, "El correo o la contraseña no son correctos.")
            self.assertNotIn("_auth_user_id", self.client.session)

    def test_external_next_url_is_not_followed(self):
        response = self.client.post(reverse("accounts:login"), {"username": self.user.email, "password": "A-secure-password-42", "next": "https://example.net/steal"})
        self.assertEqual(response.url, reverse("dashboard:home"))

    def test_login_and_logout_require_csrf(self):
        client = Client(enforce_csrf_checks=True)
        self.assertEqual(client.post(reverse("accounts:login"), {}).status_code, 403)
        client.force_login(self.user)
        self.assertEqual(client.post(reverse("accounts:logout")).status_code, 403)
        client.get(reverse("dashboard:athlete"))
        token = client.cookies["csrftoken"].value
        self.assertEqual(client.post(reverse("accounts:logout"), {"csrfmiddlewaretoken": token}).status_code, 302)

    def test_preferences_update_only_current_user_and_validate_timezone(self):
        other = User.objects.create_user("other@example.com")
        self.client.force_login(self.user)
        response = self.client.post(reverse("accounts:preferences"), {"timezone": "Europe/Madrid", "id": str(other.pk), "email": other.email, "is_staff": "true"}, follow=True)
        self.assertContains(response, "Tu zona horaria se guardó correctamente.")
        self.user.refresh_from_db()
        other.refresh_from_db()
        self.assertEqual(self.user.timezone, "Europe/Madrid")
        self.assertEqual(self.user.email, "athlete@example.com")
        self.assertFalse(self.user.is_staff)
        self.assertEqual(other.timezone, "America/Santiago")
        self.client.post(reverse("accounts:preferences"), {"timezone": "Unknown/Invalid"})
        self.user.refresh_from_db()
        self.assertEqual(self.user.timezone, "Europe/Madrid")

    def test_preferences_do_not_overwrite_concurrent_account_changes(self):
        from django.contrib.messages.storage.fallback import FallbackStorage
        from django.test import RequestFactory
        from .views import preferences

        request = RequestFactory().post(reverse("accounts:preferences"), {"timezone": "Europe/Madrid"})
        request.user = User.objects.get(pk=self.user.pk)
        request.session = {}
        request._messages = FallbackStorage(request)
        # Una actualización administrativa ocurre después de cargar request.user.
        User.objects.filter(pk=self.user.pk).update(is_active=False, first_name="Actualizado")
        self.assertEqual(preferences(request).status_code, 302)
        self.user.refresh_from_db()
        self.assertFalse(self.user.is_active)
        self.assertEqual(self.user.first_name, "Actualizado")
        self.assertEqual(self.user.timezone, "Europe/Madrid")

    def test_timezone_middleware_activates_user_zone(self):
        from django.test import RequestFactory
        from .middleware import UserTimezoneMiddleware
        request = RequestFactory().get("/")
        self.user.timezone = "Asia/Tokyo"
        request.user = self.user
        moment = datetime(2026, 10, 15, 0, 0, tzinfo=dt_timezone.utc)
        middleware = UserTimezoneMiddleware(lambda req: timezone.localtime(moment).hour)
        with timezone.override(ZoneInfo("UTC")):
            self.assertEqual(middleware(request), 9)
            self.assertEqual(str(timezone.get_current_timezone()), "UTC")

    def test_deactivation_blocks_an_existing_session(self):
        self.client.force_login(self.user)
        self.assertEqual(self.client.get(reverse("dashboard:athlete")).status_code, 200)
        self.user.is_active = False
        self.user.save()
        self.assertEqual(self.client.get(reverse("dashboard:athlete")).status_code, 302)

    def test_admin_pages_and_profile_inlines(self):
        admin = User.objects.create_superuser("admin@example.com", "A-secure-password-42")
        self.client.force_login(admin)
        for url in ["admin:index", "admin:accounts_user_changelist", "admin:accounts_user_add", "admin:accounts_coachprofile_add", "admin:accounts_athleteprofile_add"]:
            self.assertEqual(self.client.get(reverse(url)).status_code, 200)
        response = self.client.get(reverse("admin:accounts_user_change", args=[self.user.pk]))
        self.assertContains(response, "athlete_profile")
        self.assertContains(response, "coach_profile")
        self.assertEqual(self.client.get(reverse("admin:accounts_user_delete", args=[self.user.pk])).status_code, 403)

    def test_nonstaff_cannot_access_admin(self):
        self.client.force_login(self.user)
        self.assertEqual(self.client.get(reverse("admin:index")).status_code, 302)

    def test_admin_can_create_an_account_with_both_profiles(self):
        admin = User.objects.create_superuser("admin@example.com", "A-secure-password-42")
        self.client.force_login(admin)
        response = self.client.post(reverse("admin:accounts_user_add"), {
            "email": "New@Example.COM", "first_name": "Nueva", "last_name": "Cuenta",
            "timezone": "America/Santiago", "password1": "A-secure-password-42",
            "password2": "A-secure-password-42", "_save": "Guardar",
            "coach_profile-TOTAL_FORMS": "1", "coach_profile-INITIAL_FORMS": "0",
            "coach_profile-MIN_NUM_FORMS": "0", "coach_profile-MAX_NUM_FORMS": "1",
            "coach_profile-0-display_name": "Nueva entrenadora", "coach_profile-0-bio": "",
            "athlete_profile-TOTAL_FORMS": "1", "athlete_profile-INITIAL_FORMS": "0",
            "athlete_profile-MIN_NUM_FORMS": "0", "athlete_profile-MAX_NUM_FORMS": "1",
            "athlete_profile-0-create_profile": "on",
            "athlete_profile-0-experience_level": "unspecified",
        })
        self.assertEqual(response.status_code, 302)
        user = User.objects.get(email="new@example.com")
        self.assertTrue(user.check_password("A-secure-password-42"))
        self.assertEqual(user.coach_profile.display_name, "Nueva entrenadora")
        self.assertEqual(user.athlete_profile.experience_level, "unspecified")


class PublicRegistrationGoogleAndProfileActivationTests(TestCase):
    def test_login_page_offers_self_registration_and_google_option(self):
        response = self.client.get(reverse("accounts:login"))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, reverse("accounts:register"))
        self.assertContains(response, "Continuar con Google")

    def test_public_email_registration_creates_athlete_coach_or_both_and_logs_in(self):
        # 1. Solo atleta con datos opcionales
        res_athlete = self.client.post(
            reverse("accounts:register"),
            {
                "first_name": "Sofía",
                "last_name": "Rojas",
                "email": "  SOFIA@Example.COM ",
                "role_choice": "athlete",
                "experience_level": "intermediate",
                "training_started_on": "2024-03-01",
                "timezone": "America/Santiago",
                "password1": "Fuerza-Segura-2026!",
                "password2": "Fuerza-Segura-2026!",
            },
        )
        self.assertRedirects(res_athlete, reverse("dashboard:home"), fetch_redirect_response=False)
        sofia = User.objects.get(email="sofia@example.com")
        self.assertEqual(sofia.registration_source, User.RegistrationSource.SELF_EMAIL)
        self.assertTrue(AthleteProfile.objects.filter(user=sofia).exists())
        self.assertFalse(CoachProfile.objects.filter(user=sofia).exists())
        self.assertEqual(sofia.athlete_profile.experience_level, "intermediate")
        self.assertEqual(sofia.athlete_profile.training_started_on, date(2024, 3, 1))
        self.assertFalse(sofia.is_staff or sofia.is_superuser)
        self.assertEqual(self.client.get(reverse("dashboard:athlete")).status_code, 200)
        self.client.post(reverse("accounts:logout"))

        # 2. Solo entrenador con display_name
        res_coach = self.client.post(
            reverse("accounts:register"),
            {
                "first_name": "Matías",
                "email": "matias@example.com",
                "role_choice": "coach",
                "coach_display_name": "Coach Mati",
                "coach_bio": "Fuerza y potencia",
                "timezone": "America/Santiago",
                "password1": "Fuerza-Segura-2026!",
                "password2": "Fuerza-Segura-2026!",
            },
        )
        self.assertRedirects(res_coach, reverse("dashboard:home"), fetch_redirect_response=False)
        matias = User.objects.get(email="matias@example.com")
        self.assertEqual(matias.coach_profile.display_name, "Coach Mati")
        self.assertFalse(AthleteProfile.objects.filter(user=matias).exists())
        self.client.post(reverse("accounts:logout"))

        # 3. Ambos perfiles
        res_both = self.client.post(
            reverse("accounts:register"),
            {
                "first_name": "Camila",
                "email": "camila@example.com",
                "role_choice": "both",
                "timezone": "America/Santiago",
                "password1": "Fuerza-Segura-2026!",
                "password2": "Fuerza-Segura-2026!",
            },
        )
        self.assertRedirects(res_both, reverse("dashboard:home"), fetch_redirect_response=False)
        camila = User.objects.get(email="camila@example.com")
        self.assertTrue(AthleteProfile.objects.filter(user=camila).exists())
        self.assertTrue(CoachProfile.objects.filter(user=camila).exists())
        self.assertEqual(camila.coach_profile.display_name, "Camila")

    def test_public_registration_rejects_duplicate_email_and_mismatched_passwords(self):
        User.objects.create_user("existing@example.com", "Fuerza-Segura-2026!")
        dup_res = self.client.post(
            reverse("accounts:register"),
            {
                "first_name": "Dup",
                "email": "EXISTING@example.com",
                "role_choice": "athlete",
                "timezone": "America/Santiago",
                "password1": "Fuerza-Segura-2026!",
                "password2": "Fuerza-Segura-2026!",
            },
        )
        self.assertEqual(dup_res.status_code, 200)
        self.assertContains(dup_res, "Ya existe una cuenta registrada con este correo")

        mismatch_res = self.client.post(
            reverse("accounts:register"),
            {
                "first_name": "Ana",
                "email": "ana@example.com",
                "role_choice": "athlete",
                "timezone": "America/Santiago",
                "password1": "Fuerza-Segura-2026!",
                "password2": "Otra-Clave-Distinta-2026!",
            },
        )
        self.assertEqual(mismatch_res.status_code, 200)
        self.assertFalse(User.objects.filter(email="ana@example.com").exists())

    @override_settings(GOOGLE_OAUTH_ENABLED=False)
    def test_google_login_disabled_redirects_with_clear_message(self):
        response = self.client.post(reverse("accounts:google_login"), follow=True)
        self.assertRedirects(response, reverse("accounts:register"))
        self.assertContains(response, "El acceso con Google aún no está configurado")

    @override_settings(
        GOOGLE_OAUTH_ENABLED=True,
        GOOGLE_OAUTH_CLIENT_ID="test-client-id",
        GOOGLE_OAUTH_CLIENT_SECRET="test-client-secret",
    )
    def test_google_oauth_flow_creates_account_validates_state_and_links_existing_email(self):
        # 1. Inicia redirección con state y PKCE S256
        start_res = self.client.post(reverse("accounts:google_login"), {"role_choice": "coach"})
        self.assertEqual(start_res.status_code, 302)
        parsed = urlparse(start_res.url)
        query = parse_qs(parsed.query)
        self.assertEqual(parsed.netloc, "accounts.google.com")
        self.assertEqual(query["code_challenge_method"], ["S256"])
        state = query["state"][0]

        # 2. State inválido rechazado (sin borrar la sesión válida si se prueba aparte)
        bad_client = Client()
        bad_res = bad_client.get(reverse("accounts:google_callback"), {"code": "abc", "state": "forged"}, follow=True)
        self.assertRedirects(bad_res, reverse("accounts:login"))
        self.assertContains(bad_res, "sesión de verificación con Google no es válida")

        # 3. Correo no verificado en Google rechazado
        with patch(
            "accounts.views.exchange_google_code_for_userinfo",
            return_value={"sub": "g-sub-1", "email": "unverified@example.com", "email_verified": False},
        ):
            unverified_res = self.client.get(
                reverse("accounts:google_callback"),
                {"code": "auth-code", "state": state},
                follow=True,
            )
            self.assertRedirects(unverified_res, reverse("accounts:login"))
            self.assertContains(unverified_res, "correo electrónico verificado")
            self.assertFalse(User.objects.filter(email="unverified@example.com").exists())

        # 4. Nuevo flujo exitoso crea cuenta Google OAuth + perfil elegido
        start_res2 = self.client.post(reverse("accounts:google_login"), {"role_choice": "coach"})
        state2 = parse_qs(urlparse(start_res2.url).query)["state"][0]
        with patch(
            "accounts.views.exchange_google_code_for_userinfo",
            return_value={
                "sub": "google-uid-100",
                "email": "GoogleUser@Example.COM",
                "email_verified": True,
                "given_name": "Elena",
                "family_name": "Vargas",
            },
        ):
            ok_res = self.client.get(reverse("accounts:google_callback"), {"code": "auth-code-2", "state": state2})
            self.assertRedirects(ok_res, reverse("dashboard:home"), fetch_redirect_response=False)

        elena = User.objects.get(email="googleuser@example.com")
        self.assertEqual(elena.registration_source, User.RegistrationSource.GOOGLE_OAUTH)
        self.assertEqual(elena.google_sub, "google-uid-100")
        self.assertIsNotNone(elena.email_verified_at)
        self.assertFalse(elena.has_usable_password())
        self.assertTrue(CoachProfile.objects.filter(user=elena).exists())
        self.assertEqual(elena.coach_profile.display_name, "Elena Vargas")
        self.client.post(reverse("accounts:logout"))

        # 5. Cuenta existente creada por correo se vincula al sub de Google en primer acceso coincidente
        existing = User.objects.create_user("local@example.com", "Fuerza-Segura-2026!", first_name="Pablo")
        AthleteProfile.objects.create(user=existing)
        start_res3 = self.client.post(reverse("accounts:google_login"), {"role_choice": ""})
        state3 = parse_qs(urlparse(start_res3.url).query)["state"][0]
        with patch(
            "accounts.views.exchange_google_code_for_userinfo",
            return_value={"sub": "google-uid-200", "email": "local@example.com", "email_verified": True},
        ):
            link_res = self.client.get(reverse("accounts:google_callback"), {"code": "auth-code-3", "state": state3})
            self.assertRedirects(link_res, reverse("dashboard:home"), fetch_redirect_response=False)
        existing.refresh_from_db()
        self.assertEqual(existing.google_sub, "google-uid-200")
        self.assertEqual(existing.first_name, "Pablo")
        self.client.post(reverse("accounts:logout"))

        # 6. Otro sub distinto para el mismo correo es rechazado
        start_res4 = self.client.post(reverse("accounts:google_login"), {"role_choice": ""})
        state4 = parse_qs(urlparse(start_res4.url).query)["state"][0]
        with patch(
            "accounts.views.exchange_google_code_for_userinfo",
            return_value={"sub": "google-uid-999", "email": "local@example.com", "email_verified": True},
        ):
            conflict_res = self.client.get(
                reverse("accounts:google_callback"),
                {"code": "auth-code-4", "state": state4},
                follow=True,
            )
            self.assertRedirects(conflict_res, reverse("accounts:login"))
            self.assertContains(conflict_res, "ya está vinculada a otra identidad de Google")

    def test_user_can_activate_second_profile_from_preferences_and_empty_state(self):
        # Usuario sin perfiles puede activar atleta desde pantalla inicial
        empty_user = User.objects.create_user("empty_self@example.com", "Fuerza-Segura-2026!", first_name="Laura")
        self.client.force_login(empty_user)
        self.assertEqual(
            self.client.post(
                reverse("accounts:activate_profile"),
                {"role_choice": "athlete", "experience_level": "beginner", "next_target": "dashboard:home"},
            ).status_code,
            302,
        )
        self.assertTrue(AthleteProfile.objects.filter(user=empty_user).exists())
        self.assertFalse(CoachProfile.objects.filter(user=empty_user).exists())

        # Luego activa perfil de entrenador desde Mi cuenta y puede cambiar de vista
        self.assertRedirects(
            self.client.post(
                reverse("accounts:activate_profile"),
                {
                    "role_choice": "coach",
                    "coach_display_name": "Laura Coach",
                    "next_target": "accounts:preferences",
                },
            ),
            reverse("accounts:preferences"),
        )
        self.assertTrue(CoachProfile.objects.filter(user=empty_user).exists())
        self.assertRedirects(
            self.client.post(reverse("dashboard:switch_view"), {"view": "coach"}),
            reverse("dashboard:coach"),
        )

    def test_blank_google_sub_is_normalized_to_null_and_blocked_by_check_constraint(self):
        user = User.objects.create_user("norm@example.com", "Fuerza-Segura-2026!", google_sub="   ")
        user.refresh_from_db()
        self.assertIsNone(user.google_sub)
        with self.assertRaises(IntegrityError), transaction.atomic():
            User.objects.filter(pk=user.pk).update(google_sub="")

    def test_ai_api_bearer_tokens_scopes_cross_isolation_and_revocation(self):
        from .models import ApiAccessToken

        user = User.objects.create_user("ia_ath@example.com", "Fuerza-Segura-2026!", first_name="Sofía")
        ath = AthleteProfile.objects.create(user=user)
        other_user = User.objects.create_user("ia_other@example.com", "Fuerza-Segura-2026!")
        other_ath = AthleteProfile.objects.create(user=other_user)

        # Sin Bearer token -> 401
        self.assertEqual(self.client.get("/api/v1/me/").status_code, 401)

        # Emitir token vía UI con scopes limitados
        self.client.force_login(user)
        create_res = self.client.post(
            reverse("accounts:preferences"),
            {
                "action": "create_api_token",
                "token_name": "Agente IA",
                "scopes": ["workouts", "consolidation"],
            },
            follow=True,
        )
        self.assertEqual(create_res.status_code, 200)
        tok_obj = ApiAccessToken.objects.get(user=user, name="Agente IA")

        # Generamos otro token explícito para conocer el raw_token en test
        tok2, raw_token = ApiAccessToken.issue_token(
            user=user,
            name="Agente Directo",
            scopes=["workouts", "consolidation"],
        )
        # El hash almacenado nunca coincide con el raw_token en claro
        self.assertNotEqual(tok2.token_hash, raw_token)
        self.client.logout()

        headers = {"HTTP_AUTHORIZATION": f"Bearer {raw_token}"}
        me_res = self.client.get("/api/v1/me/", **headers)
        self.assertEqual(me_res.status_code, 200)
        self.assertEqual(me_res.json()["user"]["id"], str(user.pk))

        self.assertEqual(self.client.get("/api/v1/workouts/", **headers).status_code, 200)
        self.assertEqual(self.client.get("/api/v1/athlete/summary/", **headers).status_code, 200)
        # Scope no autorizado -> 403
        self.assertEqual(self.client.get("/api/v1/nutrition/", **headers).status_code, 403)
        # Solo lectura (POST rechazado con 405)
        self.assertEqual(self.client.post("/api/v1/workouts/", **headers).status_code, 405)
        # Aislamiento entre atletas -> 403
        self.assertEqual(
            self.client.get(f"/api/v1/workouts/?athlete_id={other_ath.pk}", **headers).status_code,
            403,
        )

        # Revocación inmediata -> 401
        tok2.revoke()
        self.assertEqual(self.client.get("/api/v1/me/", **headers).status_code, 401)

    def test_ai_api_coach_write_endpoints_permissions_and_plan_creation(self):
        import json
        from datetime import date, timedelta
        from django.utils import timezone
        from exercises.models import Exercise
        from exercises.services import seed_default_exercises_for_operator
        from .models import ApiAccessToken

        coach_user = User.objects.create_user("ia_coach@example.com", "Fuerza-Segura-2026!", first_name="CoachIA")
        CoachProfile.objects.create(user=coach_user, display_name="Coach IA")
        AthleteProfile.objects.create(user=coach_user)
        other_user = User.objects.create_user("ia_unlinked@example.com", "Fuerza-Segura-2026!")
        other_ath = AthleteProfile.objects.create(user=other_user)
        seed_default_exercises_for_operator(coach_user)
        ex = Exercise.objects.filter(is_active=True).first()

        # Token de solo lectura rechazado con 403 en endpoints de escritura
        _, ro_raw = ApiAccessToken.issue_token(user=coach_user, name="RO", scopes=["training", "consolidation"])
        ro_headers = {"HTTP_AUTHORIZATION": f"Bearer {ro_raw}"}
        self.assertEqual(
            self.client.post(
                "/api/v1/coach/weekly-review/",
                data=json.dumps({"week_start": "2026-11-16", "decision_notes": "Test"}),
                content_type="application/json",
                **ro_headers,
            ).status_code,
            403,
        )

        # Token con coach_write
        _, rw_raw = ApiAccessToken.issue_token(
            user=coach_user,
            name="RW Coach",
            scopes=["training", "consolidation", "coach_write"],
        )
        rw_headers = {"HTTP_AUTHORIZATION": f"Bearer {rw_raw}"}

        # Buscar ejercicio
        ex_res = self.client.get(f"/api/v1/exercises/?q={ex.name[:5]}", **rw_headers)
        self.assertEqual(ex_res.status_code, 200)
        self.assertGreaterEqual(ex_res.json()["count"], 1)

        # Crear plan con Top Set + Back-off + 4 semanas + descarga automática + publicar
        today = timezone.localdate()
        plan_res = self.client.post(
            "/api/v1/coach/plans/",
            data=json.dumps(
                {
                    "name": "Plan Generado por IA",
                    "starts_on": today.isoformat(),
                    "project_weeks": 4,
                    "include_deload": True,
                    "publish": True,
                    "sessions": [
                        {
                            "name": "Empuje A",
                            "scheduled_date": today.isoformat(),
                            "exercises": [
                                {
                                    "exercise_id": str(ex.pk),
                                    "mode": "ibon_top_backoff",
                                    "warmup_sets": 1,
                                    "top_reps_min": 6,
                                    "top_reps_max": 8,
                                    "backoff_count": 2,
                                }
                            ],
                        }
                    ],
                }
            ),
            content_type="application/json",
            **rw_headers,
        )
        self.assertEqual(plan_res.status_code, 201)
        self.assertEqual(plan_res.json()["plan"]["status"], "active")
        self.assertEqual(plan_res.json()["plan"]["sessions_count"], 4)

        # Crear objetivo nutricional, revisión semanal y macrociclo
        goal_res = self.client.post(
            "/api/v1/coach/nutrition-goal/",
            data=json.dumps(
                {
                    "valid_from": today.isoformat(),
                    "calories_kcal": 2300,
                    "protein_g": 150,
                    "carbohydrate_g": 290,
                    "fat_g": 60,
                }
            ),
            content_type="application/json",
            **rw_headers,
        )
        self.assertEqual(goal_res.status_code, 201)

        rev_res = self.client.post(
            "/api/v1/coach/weekly-review/",
            data=json.dumps(
                {
                    "week_start": (today - timedelta(days=today.weekday())).isoformat(),
                    "decision_notes": "Mantener 2300 kcal esta semana",
                    "calorie_adjustment_kcal": 0,
                    "cardio_target_minutes": 150,
                }
            ),
            content_type="application/json",
            **rw_headers,
        )
        self.assertEqual(rev_res.status_code, 201)

        # No puede escribir sobre un atleta sin vínculo activo -> 403
        cross_res = self.client.post(
            "/api/v1/coach/weekly-review/",
            data=json.dumps(
                {
                    "athlete_id": str(other_ath.pk),
                    "week_start": today.isoformat(),
                    "decision_notes": "Intento no autorizado",
                }
            ),
            content_type="application/json",
            **rw_headers,
        )
        self.assertEqual(cross_res.status_code, 403)

