from django.core.management.base import BaseCommand, CommandError

from accounts.models import User
from exercises.services import seed_default_exercises_for_operator


class Command(BaseCommand):
    help = "Puebla el catálogo global inicial de músculos, equipamiento y ejercicios base."

    def handle(self, *args, **options):
        operator = User.objects.filter(is_active=True, is_staff=True).order_by("created_at").first()
        if operator is None:
            operator = User.objects.filter(is_active=True, coach_profile__isnull=False).order_by("created_at").first()
        if operator is None:
            raise CommandError("Crea primero un superusuario o una cuenta de entrenador para atribuir el catálogo inicial.")
        created = seed_default_exercises_for_operator(operator)
        self.stdout.write(self.style.SUCCESS(f"Catálogo verificado/cargado ({len(created)} ejercicios base)."))
