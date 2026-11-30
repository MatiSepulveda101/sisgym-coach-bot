from datetime import date, time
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

from .models import (
    DailyNutritionLog,
    Food,
    Meal,
    MealItem,
    MealType,
    NutritionGoal,
    NutritionSource,
    PlannedMeal,
    RecordingMode,
    ReferenceUnit,
)
from .services import (
    add_meal_with_item,
    build_athlete_nutrition_overview,
    create_food,
    create_nutrition_goal,
    import_foods_catalog_from_json,
    create_planned_meal,
    ensure_default_foods,
    record_daily_nutrition_log,
    resolve_goal_for_date,
)


class NutritionModuleTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.coach_user = User.objects.create_user("coach@example.com", "Pass-12345", first_name="Carlos")
        cls.coach = CoachProfile.objects.create(user=cls.coach_user, display_name="Coach Carlos")

        cls.other_coach_user = User.objects.create_user("othercoach@example.com", "Pass-12345", first_name="Pedro")
        cls.other_coach = CoachProfile.objects.create(user=cls.other_coach_user, display_name="Coach Pedro")

        cls.athlete_user = User.objects.create_user("athlete@example.com", "Pass-12345", first_name="Lucia")
        cls.athlete = AthleteProfile.objects.create(user=cls.athlete_user)

    def test_nutrition_goal_versioning_auto_closes_previous_and_gist_blocks_overlaps(self):
        g1 = create_nutrition_goal(
            actor=self.athlete_user,
            athlete_profile=self.athlete,
            valid_from=date(2026, 11, 1),
            calories_kcal=Decimal("2400"),
            protein_g=Decimal("160"),
            carbohydrate_g=Decimal("260"),
            fat_g=Decimal("80"),
            notes="Bloque 1",
        )
        self.assertIsNone(g1.valid_to)

        # Crear objetivo desde el 2026-11-16 cierra g1 automáticamente en 2026-11-15
        g2 = create_nutrition_goal(
            actor=self.athlete_user,
            athlete_profile=self.athlete,
            valid_from=date(2026, 11, 16),
            calories_kcal=Decimal("2700"),
            protein_g=Decimal("170"),
            carbohydrate_g=Decimal("325"),
            fat_g=Decimal("80"),
            notes="Bloque 2",
        )
        g1.refresh_from_db()
        self.assertEqual(g1.valid_to, date(2026, 11, 15))
        self.assertIsNone(g2.valid_to)

        # Intentar crear objetivo superpuesto en el servicio -> ValidationError
        with self.assertRaises(ValidationError):
            create_nutrition_goal(
                actor=self.athlete_user,
                athlete_profile=self.athlete,
                valid_from=date(2026, 11, 10),
                valid_to=date(2026, 11, 20),
                protein_g=Decimal("150"),
                carbohydrate_g=Decimal("200"),
                fat_g=Decimal("60"),
            )

        # Verificar restricción GiST nutr_goal_no_overlap_excl directamente en PostgreSQL
        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                NutritionGoal.objects.create(
                    athlete=self.athlete,
                    valid_from=date(2026, 11, 15),
                    valid_to=date(2026, 11, 18),
                    protein_g=Decimal("150"),
                    carbohydrate_g=Decimal("200"),
                    fat_g=Decimal("60"),
                    created_by=self.athlete_user,
                )

        # Fechas desordenadas rechazadas
        with self.assertRaises(ValidationError):
            create_nutrition_goal(
                actor=self.athlete_user,
                athlete_profile=self.athlete,
                valid_from=date(2026, 12, 10),
                valid_to=date(2026, 12, 5),
                protein_g=Decimal("150"),
                carbohydrate_g=Decimal("200"),
                fat_g=Decimal("60"),
            )

    def test_daily_nutrition_log_preserves_nulls_distinguishes_atwater_and_matches_historical_goal(self):
        self.client.force_login(self.athlete_user)

        # Meta histórica #1 (1 al 15 nov): 2200 kcal / 150g P
        g1 = create_nutrition_goal(
            actor=self.athlete_user,
            athlete_profile=self.athlete,
            valid_from=date(2026, 11, 1),
            valid_to=date(2026, 11, 15),
            calories_kcal=Decimal("2200"),
            protein_g=Decimal("150"),
            carbohydrate_g=Decimal("240"),
            fat_g=Decimal("71"),
        )
        # Meta #2 (16 nov en adelante) sin calorías explícitas -> effective_calories_kcal usa 4P+4C+9G (170*4 + 300*4 + 70*9 = 2510)
        g2 = create_nutrition_goal(
            actor=self.athlete_user,
            athlete_profile=self.athlete,
            valid_from=date(2026, 11, 16),
            protein_g=Decimal("170"),
            carbohydrate_g=Decimal("300"),
            fat_g=Decimal("70"),
        )
        self.assertIsNone(g2.calories_kcal)
        self.assertEqual(g2.atwater_calories_kcal, Decimal("2510.00"))
        self.assertEqual(g2.effective_calories_kcal, Decimal("2510.00"))

        # Log 12 nov vía HTTP con todos los macros pero calorías medidas distintas (2180 vs Atwater 155*4+230*4+68*9 = 2152)
        res1 = self.client.post(
            reverse("nutrition:my_nutrition"),
            {
                "action": "record_log",
                "date": "2026-11-12",
                "calories_kcal": "2180",
                "protein_g": "155",
                "carbohydrate_g": "230",
                "fat_g": "68",
                "water_ml": "2600",
                "notes": "Día estable",
            },
        )
        self.assertRedirects(res1, reverse("nutrition:my_nutrition"))

        # Log 17 nov vía servicio con solo proteína y agua -> calories_kcal, carbs y fat deben quedar NULL (nunca 0)
        log2 = record_daily_nutrition_log(
            actor=self.athlete_user,
            athlete_profile=self.athlete,
            log_date=date(2026, 11, 17),
            protein_g=Decimal("165"),
            water_ml=3000,
        )
        self.assertIsNone(log2.calories_kcal)
        self.assertIsNone(log2.carbohydrate_g)
        self.assertIsNone(log2.fat_g)
        self.assertIsNone(log2.atwater_estimate_kcal)

        # Rechazar modo 'meals' en esta etapa y valores negativos
        with self.assertRaises(ValidationError):
            record_daily_nutrition_log(
                actor=self.athlete_user,
                athlete_profile=self.athlete,
                log_date=date(2026, 11, 18),
                calories_kcal=Decimal("2000"),
                recording_mode=RecordingMode.MEALS,
            )
        with self.assertRaises(ValidationError):
            record_daily_nutrition_log(
                actor=self.athlete_user,
                athlete_profile=self.athlete,
                log_date=date(2026, 11, 18),
                protein_g=Decimal("-10"),
            )

        # Restricción UNIQUE(athlete, date) en PostgreSQL
        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                DailyNutritionLog.objects.create(
                    athlete=self.athlete,
                    date=date(2026, 11, 12),
                    recorded_by=self.athlete_user,
                )

        # Emparejamiento histórico: 12 nov empareja con g1, 17 nov empareja con g2
        overview = build_athlete_nutrition_overview(self.athlete, reference_date=date(2026, 11, 17))
        self.assertEqual(overview["current_goal"].pk, g2.pk)
        card_nov12 = next(c for c in overview["log_cards"] if c["log"].date == date(2026, 11, 12))
        card_nov17 = next(c for c in overview["log_cards"] if c["log"].date == date(2026, 11, 17))

        self.assertEqual(card_nov12["matched_goal"].pk, g1.pk)
        self.assertEqual(card_nov12["direct_calories_kcal"], Decimal("2180.00"))
        # Atwater: 155*4 + 230*4 + 68*9 = 620 + 920 + 612 = 2152.00
        self.assertEqual(card_nov12["estimated_calories_kcal"], Decimal("2152.00"))
        self.assertEqual(card_nov12["calories_diff"], Decimal("-20.00"))

        self.assertEqual(card_nov17["matched_goal"].pk, g2.pk)
        self.assertIsNone(card_nov17["direct_calories_kcal"])
        self.assertIsNone(card_nov17["calories_diff"])
        self.assertEqual(card_nov17["protein_diff"], Decimal("-5.00"))
        self.assertEqual(overview["avg_kcal_7d"], Decimal("2180.0"))
        self.assertEqual(overview["avg_prot_7d"], Decimal("160.0"))

    def test_coach_authorization_grant_levels_revocation_and_termination_for_nutrition(self):
        rel = create_relationship_invitation(actor=self.coach_user, target_email=self.athlete_user.email)
        accept_relationship(relationship_id=rel.pk, actor=self.athlete_user)

        create_nutrition_goal(
            actor=self.athlete_user,
            athlete_profile=self.athlete,
            valid_from=date(2026, 11, 1),
            calories_kcal=Decimal("2300"),
            protein_g=Decimal("160"),
            carbohydrate_g=Decimal("250"),
            fat_g=Decimal("73"),
        )

        # 1. Entrenador con TRAINING y MEASUREMENTS edit, pero SIN NUTRITION -> 403
        set_category_grant(
            relationship_id=rel.pk,
            actor=self.athlete_user,
            category=DataAccessGrant.Category.TRAINING,
            can_view=True,
            can_edit=True,
        )
        set_category_grant(
            relationship_id=rel.pk,
            actor=self.athlete_user,
            category=DataAccessGrant.Category.MEASUREMENTS,
            can_view=True,
            can_edit=True,
        )
        self.client.force_login(self.coach_user)
        self.assertEqual(
            self.client.get(reverse("nutrition:athlete_nutrition", args=[self.athlete.pk])).status_code,
            403,
        )

        # 2. Otorgar NUTRITION Solo lectura -> GET 200, POST 403
        set_category_grant(
            relationship_id=rel.pk,
            actor=self.athlete_user,
            category=DataAccessGrant.Category.NUTRITION,
            can_view=True,
            can_edit=False,
        )
        self.assertContains(self.client.get(reverse("nutrition:coach_list")), "Solo lectura")
        tab_res = self.client.get(reverse("coaching:athlete_detail", args=[self.athlete.pk]) + "?tab=nutrition")
        self.assertContains(tab_res, "2300 kcal")
        self.assertEqual(
            self.client.get(reverse("nutrition:athlete_nutrition", args=[self.athlete.pk])).status_code,
            200,
        )
        self.assertEqual(
            self.client.post(
                reverse("nutrition:athlete_nutrition", args=[self.athlete.pk]),
                {
                    "action": "create_goal",
                    "valid_from": "2026-11-16",
                    "protein_g": "180",
                    "carbohydrate_g": "280",
                    "fat_g": "75",
                },
            ).status_code,
            403,
        )

        # 3. Otorgar NUTRITION Lectura y edición -> crea objetivo y log como COACH_MANUAL
        set_category_grant(
            relationship_id=rel.pk,
            actor=self.athlete_user,
            category=DataAccessGrant.Category.NUTRITION,
            can_view=True,
            can_edit=True,
        )
        post_goal = self.client.post(
            reverse("nutrition:athlete_nutrition", args=[self.athlete.pk]),
            {
                "action": "create_goal",
                "valid_from": "2026-11-16",
                "calories_kcal": "2600",
                "protein_g": "175",
                "carbohydrate_g": "310",
                "fat_g": "73",
                "notes": "Ajuste coach",
            },
        )
        self.assertRedirects(post_goal, reverse("nutrition:athlete_nutrition", args=[self.athlete.pk]))
        post_log = self.client.post(
            reverse("nutrition:athlete_nutrition", args=[self.athlete.pk]),
            {
                "action": "record_log",
                "date": "2026-11-16",
                "calories_kcal": "2580",
                "protein_g": "174",
            },
        )
        self.assertRedirects(post_log, reverse("nutrition:athlete_nutrition", args=[self.athlete.pk]))
        coach_log = DailyNutritionLog.objects.get(athlete=self.athlete, date=date(2026, 11, 16))
        self.assertEqual(coach_log.source, NutritionSource.COACH_MANUAL)
        self.assertEqual(coach_log.recorded_by_id, self.coach_user.pk)

        # Entrenador ajeno siempre recibe 403
        self.client.force_login(self.other_coach_user)
        self.assertEqual(
            self.client.get(reverse("nutrition:athlete_nutrition", args=[self.athlete.pk])).status_code,
            403,
        )

        # 4. Revocar grant NUTRITION -> entrenador autor pierde acceso inmediato
        revoke_category_grant(
            relationship_id=rel.pk,
            actor=self.athlete_user,
            category=DataAccessGrant.Category.NUTRITION,
            reason="Cierre etapa nutricional",
        )
        self.client.force_login(self.coach_user)
        self.assertEqual(
            self.client.get(reverse("nutrition:athlete_nutrition", args=[self.athlete.pk])).status_code,
            403,
        )
        with self.assertRaises(PermissionDenied):
            record_daily_nutrition_log(
                actor=self.coach_user,
                athlete_profile=self.athlete,
                log_date=date(2026, 11, 17),
                calories_kcal=Decimal("2500"),
            )

        # 5. Reotorgar y finalizar vínculo -> entrenador pierde acceso, atleta conserva historial
        set_category_grant(
            relationship_id=rel.pk,
            actor=self.athlete_user,
            category=DataAccessGrant.Category.NUTRITION,
            can_view=True,
            can_edit=True,
        )
        end_relationship(relationship_id=rel.pk, actor=self.athlete_user, reason="Fin del servicio")
        self.assertEqual(
            self.client.get(reverse("nutrition:athlete_nutrition", args=[self.athlete.pk])).status_code,
            403,
        )
        self.client.force_login(self.athlete_user)
        ath_res = self.client.get(reverse("nutrition:my_nutrition"))
        self.assertContains(ath_res, "Ajuste coach")

    def test_stage11_foods_meals_immutable_snapshot_and_meals_mode_derivation(self):
        ensure_default_foods(self.athlete_user)
        self.assertGreaterEqual(Food.objects.count(), 10)

        chicken = create_food(
            actor=self.athlete_user,
            name="Pechuga plancha test",
            reference_quantity=Decimal("100"),
            reference_unit=ReferenceUnit.GRAMS_100,
            calories_kcal=Decimal("160"),
            protein_g=Decimal("30"),
            carbohydrate_g=Decimal("0"),
            fat_g=Decimal("4"),
        )
        # Día tenía primero un daily_total de 3000 kcal: al pasar a meals NO se suma con el total manual
        target_day = date(2026, 11, 20)
        record_daily_nutrition_log(
            actor=self.athlete_user,
            athlete_profile=self.athlete,
            log_date=target_day,
            calories_kcal=Decimal("3000"),
        )

        item = add_meal_with_item(
            actor=self.athlete_user,
            athlete_profile=self.athlete,
            log_date=target_day,
            meal_type=MealType.LUNCH,
            food=chicken,
            quantity=Decimal("200"),
        )
        self.assertEqual(item.snapshot_calories_kcal, Decimal("320.00"))
        self.assertEqual(item.snapshot_protein_g, Decimal("60.000"))

        daily_log = DailyNutritionLog.objects.get(athlete=self.athlete, date=target_day)
        self.assertEqual(daily_log.recording_mode, RecordingMode.MEALS)
        self.assertEqual(daily_log.calories_kcal, Decimal("320.00"))
        self.assertEqual(daily_log.protein_g, Decimal("60.000"))

        # Editar alimento del catálogo futuro NO modifica la instantánea histórica del MealItem
        chicken.name = "Pechuga modificada"
        chicken.calories_kcal = Decimal("999.00")
        chicken.save()
        item.refresh_from_db()
        daily_log.refresh_from_db()
        self.assertEqual(item.snapshot_food_name, "Pechuga plancha test")
        self.assertEqual(item.snapshot_calories_kcal, Decimal("320.00"))
        self.assertEqual(daily_log.calories_kcal, Decimal("320.00"))

        # Modo daily_total queda bloqueado en fechas que ya tienen comidas registradas
        with self.assertRaises(ValidationError):
            record_daily_nutrition_log(
                actor=self.athlete_user,
                athlete_profile=self.athlete,
                log_date=target_day,
                calories_kcal=Decimal("500"),
            )

        # Registro vía POST desde my_nutrition
        self.client.force_login(self.athlete_user)
        whey = Food.objects.get(name__icontains="whey")
        post_meal = self.client.post(
            reverse("nutrition:my_nutrition"),
            {
                "action": "add_meal_item",
                "date": "2026-11-20",
                "meal_type": MealType.SNACK,
                "food": str(whey.pk),
                "quantity": "1",
            },
        )
        self.assertRedirects(post_meal, reverse("nutrition:my_nutrition"))
        daily_log.refresh_from_db()
        self.assertEqual(daily_log.calories_kcal, Decimal("440.00"))
        self.assertEqual(Meal.objects.filter(daily_log=daily_log).count(), 2)

        # Vista día a día (?date=2026-11-20) e incremento rápido de agua sin alterar comidas
        day_res = self.client.get(reverse("nutrition:my_nutrition") + "?date=2026-11-20")
        self.assertEqual(day_res.status_code, 200)
        self.assertContains(day_res, "fitia-week-strip")
        self.assertContains(day_res, "Pechuga plancha test")
        self.assertNotContains(day_res, "Etapa 11")

        water_res = self.client.post(
            reverse("nutrition:my_nutrition") + "?date=2026-11-20",
            {
                "action": "add_water",
                "date": "2026-11-20",
                "return_date": "2026-11-20",
                "delta_ml": "250",
            },
        )
        self.assertRedirects(water_res, f"{reverse('nutrition:my_nutrition')}?date=2026-11-20")
        daily_log.refresh_from_db()
        self.assertEqual(daily_log.water_ml, 250)
        self.assertEqual(daily_log.calories_kcal, Decimal("440.00"))

    def test_planned_meals_checkoff_and_flexible_variable_time_manual_meals(self):
        ensure_default_foods(self.athlete_user)
        food_rice = Food.objects.get(name="Arroz blanco cocido")
        food_egg = Food.objects.get(name="Huevo entero")

        rel = create_relationship_invitation(actor=self.coach_user, target_email=self.athlete_user.email)
        accept_relationship(relationship_id=rel.pk, actor=self.athlete_user)
        set_category_grant(
            relationship_id=rel.pk,
            actor=self.athlete_user,
            category=DataAccessGrant.Category.NUTRITION,
            can_view=True,
            can_edit=True,
        )

        # Entrenador define comida pautada con hora orientativa 13:00
        pm = create_planned_meal(
            actor=self.coach_user,
            athlete_profile=self.athlete,
            title="Comida 1 del Plan",
            meal_type=MealType.LUNCH,
            suggested_time=time(13, 0),
            initial_food=food_rice,
            initial_quantity=Decimal("200"),
            notes="Ajusta la hora según tu jornada",
        )

        # Atleta la marca como cumplida en 2026-11-21 pero comió a hora real 15:40
        self.client.force_login(self.athlete_user)
        toggle_res = self.client.post(
            reverse("nutrition:my_nutrition") + "?date=2026-11-21",
            {
                "action": "toggle_planned_meal",
                "planned_meal_id": str(pm.pk),
                "date": "2026-11-21",
                "return_date": "2026-11-21",
                "eaten_at": "15:40",
            },
        )
        self.assertRedirects(toggle_res, f"{reverse('nutrition:my_nutrition')}?date=2026-11-21")
        checked_meal = Meal.objects.get(daily_log__athlete=self.athlete, daily_log__date=date(2026, 11, 21), planned_meal=pm)
        self.assertEqual(checked_meal.eaten_at, time(15, 40))

        # Atleta registra además una comida manual a hora variable (19:15)
        manual_res = self.client.post(
            reverse("nutrition:my_nutrition") + "?date=2026-11-21",
            {
                "action": "add_meal_item",
                "date": "2026-11-21",
                "return_date": "2026-11-21",
                "title": "Comida nocturna",
                "meal_type": MealType.DINNER,
                "eaten_at": "19:15",
                "food": str(food_egg.pk),
                "quantity": "100",
            },
        )
        self.assertRedirects(manual_res, f"{reverse('nutrition:my_nutrition')}?date=2026-11-21")

        # En la vista del día se muestran las horas variables reales y sin tarjetas vacías rígidas
        day_page = self.client.get(reverse("nutrition:my_nutrition") + "?date=2026-11-21")
        self.assertContains(day_page, "Comida 1 del Plan")
        self.assertContains(day_page, "15:40")
        self.assertContains(day_page, "Comida nocturna")
        self.assertContains(day_page, "19:15")
        self.assertNotContains(day_page, "Sin alimentos registrados en este tiempo de comida")

        log = DailyNutritionLog.objects.get(athlete=self.athlete, date=date(2026, 11, 21))
        self.assertEqual(log.calories_kcal, Decimal("415.00"))

        # Desmarcar comida del plan descuenta sus calorías pero conserva la comida manual
        self.client.post(
            reverse("nutrition:my_nutrition") + "?date=2026-11-21",
            {
                "action": "toggle_planned_meal",
                "planned_meal_id": str(pm.pk),
                "date": "2026-11-21",
                "return_date": "2026-11-21",
            },
        )
        log.refresh_from_db()
        self.assertEqual(log.calories_kcal, Decimal("155.00"))

    def test_food_barcode_uniqueness_and_json_catalog_import_idempotency(self):
        # 1. Crear alimento con código de barras y validar unicidad
        yogurt = create_food(
            actor=self.athlete_user,
            name="Yogurt Proteico Test",
            barcode="7801620009999",
            brand="Soprole",
            calories_kcal=Decimal("65"),
            protein_g=Decimal("10"),
            carbohydrate_g=Decimal("5"),
            fat_g=Decimal("0.5"),
        )
        self.assertIn("7801620009999", str(yogurt))
        with self.assertRaises(ValidationError):
            create_food(
                actor=self.athlete_user,
                name="Otro Yogurt Distinto",
                barcode="7801620009999",
                calories_kcal=Decimal("70"),
                protein_g=Decimal("8"),
                carbohydrate_g=Decimal("6"),
                fat_g=Decimal("1"),
            )

        # 2. Importar muestra desde nutrition/data/foods_catalog.json de forma idempotente
        first_import = import_foods_catalog_from_json(actor=self.athlete_user, limit=15)
        self.assertEqual(first_import["total_in_json"], 15)
        self.assertGreaterEqual(first_import["created"], 1)
        second_import = import_foods_catalog_from_json(actor=self.athlete_user, limit=15)
        self.assertEqual(second_import["created"], 0)
        self.assertEqual(second_import["updated"], 15)

        # 3. API DataTables del modal buscador de alimentos (búsqueda por código, filtro Chile y respuesta rápida sin <select> gigante)
        self.client.force_login(self.athlete_user)
        api_res = self.client.get(
            reverse("nutrition:food_picker_api"),
            {"draw": "1", "start": "0", "length": "10", "search[value]": "7801620009999", "scope": "chile"},
        )
        self.assertEqual(api_res.status_code, 200)
        payload = api_res.json()
        self.assertEqual(payload["recordsFiltered"], 1)
        self.assertEqual(payload["data"][0]["barcode"], "7801620009999")
        self.assertEqual(payload["data"][0]["brand"], "Soprole")

        # La vista principal carga el modal DataTables y no renderiza miles de <option> en un <select>
        page = self.client.get(reverse("nutrition:my_nutrition"))
        self.assertEqual(page.status_code, 200)
        self.assertContains(page, "food-picker-modal")
        self.assertContains(page, "food-picker-table")

    def test_soft_delete_meal_recalculates_daily_totals(self):
        from django.utils import timezone
        from nutrition.models import Meal
        from nutrition.services import add_meal_with_item, ensure_default_foods

        ensure_default_foods(self.athlete_user)
        food = Food.objects.filter(is_active=True).first()
        today = timezone.localdate()
        item = add_meal_with_item(
            actor=self.athlete_user,
            athlete_profile=self.athlete,
            log_date=today,
            meal_type="lunch",
            title="Almuerzo Test",
            food=food,
            quantity=Decimal("100"),
        )
        meal = item.meal
        self.client.force_login(self.athlete_user)
        del_res = self.client.post(
            reverse("nutrition:my_nutrition"),
            {"action": "delete_meal", "meal_id": str(meal.pk)},
        )
        self.assertEqual(del_res.status_code, 302)
        meal.refresh_from_db()
        self.assertIsNotNone(meal.deleted_at)
        self.assertEqual(meal.deleted_by_id, self.athlete_user.pk)
        meal.daily_log.refresh_from_db()
        self.assertEqual(meal.daily_log.calories_kcal, Decimal("0.00"))
