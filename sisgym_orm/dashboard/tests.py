from django.test import Client, TestCase
from django.urls import reverse
from accounts.models import AthleteProfile, CoachProfile, User


class DashboardTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.athlete = User.objects.create_user("athlete@example.com", first_name="Andrea")
        AthleteProfile.objects.create(user=cls.athlete)
        cls.coach = User.objects.create_user("coach@example.com")
        CoachProfile.objects.create(user=cls.coach, display_name="Marco")
        cls.both = User.objects.create_user("both@example.com")
        AthleteProfile.objects.create(user=cls.both)
        CoachProfile.objects.create(user=cls.both, display_name="Ambos")
        cls.empty = User.objects.create_user("empty@example.com")

    def test_all_panels_require_authentication(self):
        for name in ("dashboard:home", "dashboard:athlete", "dashboard:coach", "dashboard:switch_view", "accounts:preferences"):
            response = self.client.get(reverse(name))
            self.assertEqual(response.status_code, 302)
            self.assertTrue(response.url.startswith(reverse("accounts:login")))

    def test_each_profile_sees_only_its_options_and_backend_restricts_access(self):
        for user, allowed, forbidden, greeting in [(self.athlete, "athlete", "coach", "Andrea"), (self.coach, "coach", "athlete", "Marco")]:
            self.client.force_login(user)
            response = self.client.get(reverse(f"dashboard:{allowed}"))
            self.assertContains(response, greeting)
            self.assertNotContains(response, 'aria-label="Cambiar de vista"')
            self.assertEqual(self.client.get(reverse(f"dashboard:{forbidden}")).status_code, 403)
            self.assertEqual(self.client.post(reverse("dashboard:switch_view"), {"view": forbidden}).status_code, 403)

    def test_both_profiles_can_switch_and_preference_persists(self):
        self.client.force_login(self.both)
        self.assertRedirects(self.client.get(reverse("dashboard:home")), reverse("dashboard:athlete"))
        response = self.client.get(reverse("dashboard:athlete"))
        self.assertContains(response, 'aria-label="Cambiar de vista"')
        self.assertEqual(self.client.get(reverse("dashboard:switch_view")).status_code, 405)
        self.assertRedirects(self.client.post(reverse("dashboard:switch_view"), {"view": "coach"}), reverse("dashboard:coach"))
        self.assertRedirects(self.client.get(reverse("dashboard:home")), reverse("dashboard:coach"))
        self.assertRedirects(self.client.post(reverse("dashboard:switch_view"), {"view": "athlete"}), reverse("dashboard:athlete"))

    def test_forged_view_and_removed_profile_do_not_grant_access(self):
        self.client.force_login(self.both)
        self.client.post(reverse("dashboard:switch_view"), {"view": "coach"})
        CoachProfile.objects.filter(user=self.both).delete()
        self.assertEqual(self.client.get(reverse("dashboard:coach")).status_code, 403)
        self.assertRedirects(self.client.get(reverse("dashboard:home")), reverse("dashboard:athlete"))
        for role in ("admin", "../admin", "", "athlete/../../admin"):
            self.assertEqual(self.client.post(reverse("dashboard:switch_view"), {"view": role}).status_code, 403)

    def test_no_profile_has_explanatory_page(self):
        self.client.force_login(self.empty)
        self.assertContains(self.client.get(reverse("dashboard:home")), "Aún no tienes un perfil")
        self.assertEqual(self.client.get(reverse("dashboard:athlete")).status_code, 403)

    def test_panel_does_not_expose_another_users_data(self):
        self.client.force_login(self.athlete)
        response = self.client.get(reverse("dashboard:athlete"), {"user_id": str(self.coach.pk)})
        self.assertContains(response, "Andrea")
        self.assertNotContains(response, self.coach.email)
        self.assertNotContains(response, "Marco")

    def test_switch_view_requires_csrf(self):
        client = Client(enforce_csrf_checks=True)
        client.force_login(self.both)
        self.assertEqual(client.post(reverse("dashboard:switch_view"), {"view": "coach"}).status_code, 403)
