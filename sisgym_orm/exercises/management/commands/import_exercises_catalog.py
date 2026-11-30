from django.core.exceptions import ValidationError
from django.core.management.base import BaseCommand, CommandError

from accounts.models import User
from exercises.services import import_exercises_catalog_from_json


class Command(BaseCommand):
    help = "Importa masivamente el catálogo global de ejercicios desde exercises/data/exercises_catalog.json."

    def add_arguments(self, parser):
        parser.add_argument("--path", default=None, help="Ruta opcional a un archivo JSON alternativo.")
        parser.add_argument("--limit", type=int, default=None, help="Límite opcional de ejercicios a importar.")

    def handle(self, *args, **options):
        operator = User.objects.filter(is_active=True, is_staff=True).order_by("created_at").first()
        if operator is None:
            operator = User.objects.filter(is_active=True, coach_profile__isnull=False).order_by("created_at").first()
        if operator is None:
            operator = User.objects.filter(is_active=True).order_by("created_at").first()
        if operator is None:
            raise CommandError("Crea primero una cuenta activa para atribuir los ejercicios importados.")

        try:
            summary = import_exercises_catalog_from_json(
                actor=operator,
                json_path=options.get("path"),
                limit=options.get("limit"),
            )
        except (ValidationError, OSError) as exc:
            raise CommandError(str(exc)) from exc

        self.stdout.write(
            self.style.SUCCESS(
                f"Catálogo importado desde JSON: {summary['created']} creados, "
                f"{summary['updated']} actualizados ({summary['total_in_json']} procesados)."
            )
        )
