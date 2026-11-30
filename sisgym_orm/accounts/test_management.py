import os
from io import StringIO
from unittest.mock import patch

from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import TestCase, override_settings

from .models import AthleteProfile, CoachProfile, User


@override_settings(DEBUG=True)
class CreateTestUsersTests(TestCase):
    def run_command(self, password="A-secure-test-password-42"):
        output = StringIO()
        with patch.dict(os.environ, {"SISGYM_TEST_PASSWORD": password}):
            call_command("create_test_users", interactive=False, stdout=output)
        return output.getvalue()

    def test_command_creates_each_profile_and_preserves_existing_accounts(self):
        output = self.run_command()
        self.assertNotIn("A-secure-test-password-42", output)
        self.assertEqual(User.objects.count(), 3)
        for email, coach, athlete in [
            ("entrenador@example.test", True, False),
            ("atleta@example.test", False, True),
            ("ambos@example.test", True, True),
        ]:
            user = User.objects.get(email=email)
            self.assertEqual(CoachProfile.objects.filter(user=user).exists(), coach)
            self.assertEqual(AthleteProfile.objects.filter(user=user).exists(), athlete)
            self.assertFalse(user.is_staff or user.is_superuser)
            self.assertTrue(self.client.login(username=email, password="A-secure-test-password-42"))
        original = list(User.objects.values_list("id", "password", "updated_at"))
        self.run_command(password="Different-secure-password-42")
        self.assertEqual(list(User.objects.values_list("id", "password", "updated_at")), original)

    def test_conflict_leaves_all_accounts_unchanged(self):
        # El conflicto se encuentra después de una cuenta que falta: no crear parcialmente.
        user = User.objects.create_user("atleta@example.test", "Existing-password-42")
        with self.assertRaises(CommandError):
            self.run_command()
        self.assertEqual(User.objects.count(), 1)
        user.refresh_from_db()
        self.assertTrue(user.check_password("Existing-password-42"))
        self.assertFalse(AthleteProfile.objects.exists())
        self.assertFalse(CoachProfile.objects.exists())

    def test_missing_or_weak_password_creates_nothing(self):
        for password in ("", "123"):
            with self.assertRaises(CommandError):
                self.run_command(password=password)
            self.assertFalse(User.objects.exists())

    @override_settings(DEBUG=False)
    def test_command_is_disabled_outside_development(self):
        with self.assertRaises(CommandError):
            self.run_command()
        self.assertFalse(User.objects.exists())
