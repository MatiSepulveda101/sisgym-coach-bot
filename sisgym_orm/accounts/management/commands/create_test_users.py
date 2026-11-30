import os
from getpass import getpass

from django.conf import settings
from django.contrib.auth.password_validation import validate_password
from django.core.exceptions import ValidationError
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from accounts.models import AthleteProfile, CoachProfile, User


TEST_ACCOUNTS = (
    ("entrenador@example.test", "Entrenador", {"coach"}),
    ("atleta@example.test", "Atleta", {"athlete"}),
    ("ambos@example.test", "Ambos", {"coach", "athlete"}),
)


class Command(BaseCommand):
    help = "Crea tres cuentas de desarrollo: entrenador, atleta y ambos perfiles."

    def add_arguments(self, parser):
        parser.add_argument("--noinput", action="store_false", dest="interactive", default=True)

    @transaction.atomic
    def handle(self, *args, **options):
        if not settings.DEBUG:
            raise CommandError("Este comando requiere DJANGO_DEBUG=true y una base de desarrollo.")

        missing = []
        for email, name, expected_profiles in TEST_ACCOUNTS:
            user = User.objects.filter(email=email).first()
            if user is None:
                missing.append((email, name, expected_profiles))
                continue
            actual_profiles = set()
            if CoachProfile.objects.filter(user=user).exists():
                actual_profiles.add("coach")
            if AthleteProfile.objects.filter(user=user).exists():
                actual_profiles.add("athlete")
            if actual_profiles != expected_profiles or user.is_staff or user.is_superuser or not user.is_active:
                raise CommandError(f"La cuenta {email} ya existe con otra configuración. No se modificó ninguna cuenta.")

        if not missing:
            self.stdout.write("Las tres cuentas ya existen. Se conservaron sus contraseñas y perfiles.")
            return

        password = os.environ.get("SISGYM_TEST_PASSWORD")
        if not password and options["interactive"]:
            password = getpass("Contraseña para las nuevas cuentas de prueba: ")
            if password != getpass("Repite la contraseña: "):
                raise CommandError("Las contraseñas no coinciden.")
        if not password:
            raise CommandError("Define SISGYM_TEST_PASSWORD o ejecuta sin --noinput para elegir una contraseña.")

        try:
            for email, name, _ in missing:
                validate_password(password, User(email=email, first_name=name))
        except ValidationError as error:
            raise CommandError(" ".join(error.messages)) from error

        for email, name, profiles in missing:
            user = User.objects.create_user(
                email=email,
                password=password,
                first_name=name,
                registration_source=User.RegistrationSource.DEV_COMMAND,
            )
            if "coach" in profiles:
                CoachProfile.objects.create(user=user, display_name=name)
            if "athlete" in profiles:
                AthleteProfile.objects.create(user=user)
            self.stdout.write(self.style.SUCCESS(f"Creada: {email}"))
        self.stdout.write("Cuentas existentes conservadas. Las nuevas usan la contraseña elegida y no tienen acceso administrativo.")
