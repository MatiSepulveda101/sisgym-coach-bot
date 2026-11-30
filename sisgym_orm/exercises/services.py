import json
from pathlib import Path
import re

from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.db.models import Q

from accounts.models import CoachProfile, User

from .models import Equipment, Exercise, ExerciseEquipment, ExerciseSecondaryMuscle, MuscleGroup

DEFAULT_MUSCLE_GROUPS = (
    ("chest", "Pectoral", MuscleGroup.BodyRegion.UPPER_BODY, "Pectoral mayor y menor; empuje horizontal y aducción de hombro."),
    ("back_lats", "Espalda y dorsal ancho", MuscleGroup.BodyRegion.UPPER_BODY, "Dorsal ancho, romboides, trapecio medio e inferior."),
    ("upper_back_traps", "Espalda alta y trapecios", MuscleGroup.BodyRegion.UPPER_BODY, "Trapecio superior, medio, romboides y deltoides posterior."),
    ("shoulders", "Hombros (deltoides)", MuscleGroup.BodyRegion.UPPER_BODY, "Deltoides anterior, lateral y posterior."),
    ("biceps", "Bíceps y flexores de codo", MuscleGroup.BodyRegion.UPPER_BODY, "Bíceps braquial, braquial y braquiorradial."),
    ("triceps", "Tríceps", MuscleGroup.BodyRegion.UPPER_BODY, "Cabeza larga, lateral y medial del tríceps braquial."),
    ("forearms", "Antebrazos y agarre", MuscleGroup.BodyRegion.UPPER_BODY, "Flexores y extensores de muñeca, braquiorradial y prensión."),
    ("quadriceps", "Cuádriceps", MuscleGroup.BodyRegion.LOWER_BODY, "Vasto lateral, vasto medial, vasto intermedio y recto femoral."),
    ("hamstrings", "Isquiosurales", MuscleGroup.BodyRegion.LOWER_BODY, "Bíceps femoral, semitendinoso y semimembranoso."),
    ("glutes", "Glúteos", MuscleGroup.BodyRegion.LOWER_BODY, "Glúteo mayor, medio y menor; extensión y estabilidad de cadera."),
    ("adductors", "Aductores de cadera", MuscleGroup.BodyRegion.LOWER_BODY, "Aductor mayor, largo, corto, pectíneo y grácil."),
    ("abductors", "Abductores y glúteo medio", MuscleGroup.BodyRegion.LOWER_BODY, "Glúteo medio, glúteo menor y tensor de la fascia lata."),
    ("calves", "Pantorrillas", MuscleGroup.BodyRegion.LOWER_BODY, "Gastrocnemio y sóleo; flexión plantar del tobillo."),
    ("core", "Zona media / Core", MuscleGroup.BodyRegion.CORE, "Recto abdominal, oblicuos, transverso y erectores espinales."),
    ("lower_back", "Erectores espinales / Lumbar", MuscleGroup.BodyRegion.CORE, "Iliocostal, longísimo y multífidos; extensión e isometría espinal."),
    ("full_body", "Acondicionamiento sistémico", MuscleGroup.BodyRegion.FULL_BODY, "Patrones globales de locomoción, transporte o capacidad aeróbica."),
)

DEFAULT_EQUIPMENTS = (
    ("barbell", "Barra olímpica y discos", Equipment.Category.FREE_WEIGHT, True, "Barra estándar y discos calibrados."),
    ("ez_bar", "Barra Z (EZ)", Equipment.Category.FREE_WEIGHT, True, "Barra ondulada ergonómica para bíceps y tríceps."),
    ("trap_bar", "Barra hexagonal / Trap Bar", Equipment.Category.FREE_WEIGHT, True, "Barra hexagonal para peso muerto, encogimientos y paseo del granjero."),
    ("dumbbell", "Mancuernas", Equipment.Category.FREE_WEIGHT, True, "Par de mancuernas o mancuerna individual."),
    ("kettlebell", "Kettlebell / Pesa rusa", Equipment.Category.FREE_WEIGHT, True, "Pesa rusa para balística, empuje o acarreo."),
    ("bench", "Banco plano / regulable", Equipment.Category.BODYWEIGHT, False, "Superficie de apoyo horizontal o inclinable."),
    ("pullup_bar", "Barra de dominadas", Equipment.Category.BODYWEIGHT, False, "Barra fija o multipresa para tracción vertical."),
    ("cable_machine", "Polea / Estación de cables", Equipment.Category.CABLE, True, "Torre de poleas regulable en altura."),
    ("guided_machine", "Máquina guiada / Palanca", Equipment.Category.MACHINE, True, "Máquina de placas o carga en discos."),
    ("smith_machine", "Máquina Multipower / Smith", Equipment.Category.MACHINE, True, "Barra guiada en rieles verticales o ligeramente inclinados."),
    ("assisted_machine", "Máquina de asistencia", Equipment.Category.MACHINE, True, "Contrapeso asistido para dominadas o fondos."),
    ("resistance_band", "Banda elástica", Equipment.Category.BAND_ACCESSORY, False, "Banda de resistencia progresiva o asistencia."),
    ("medicine_ball", "Balón medicinal / Slam Ball", Equipment.Category.BAND_ACCESSORY, True, "Balón lastrado para lanzamientos y potencia de core."),
    ("stability_ball", "Balón suizo / Fitball", Equipment.Category.BAND_ACCESSORY, False, "Esfera de estabilidad para zona media e isquiosurales."),
    ("foam_roller", "Rodillo miofascial / Foam Roller", Equipment.Category.BAND_ACCESSORY, False, "Cilindro de espuma para liberación miofascial y movilidad."),
    ("bodyweight_floor", "Peso corporal / Colchoneta", Equipment.Category.BODYWEIGHT, False, "Ejecución libre sin implemento de carga."),
    ("erg_rower", "Remo ergómetro / Cardio", Equipment.Category.CARDIO, False, "Ergómetro con registro de distancia y tiempo."),
)


def default_load_convention_note(*, tracking_type, load_type, is_unilateral):
    parts = []
    if tracking_type == Exercise.TrackingType.REPS_LOAD:
        if load_type == Exercise.LoadType.EXTERNAL_WEIGHT:
            parts.append(
                "Registrar la carga externa total en kg (sumando discos más barra, o ambas mancuernas cuando se trabajen simultáneamente)."
            )
        elif load_type == Exercise.LoadType.ASSISTED:
            parts.append("Registrar los kg de asistencia como valor positivo (nunca negativo).")
        elif load_type == Exercise.LoadType.BODYWEIGHT:
            parts.append("Usar peso corporal como base; registrar en kg solo el lastre externo añadido.")
    elif tracking_type == Exercise.TrackingType.REPS_ONLY:
        parts.append("Registrar únicamente repeticiones válidas con rango de movimiento completo.")
    elif tracking_type == Exercise.TrackingType.DURATION:
        parts.append("Registrar tiempo bajo tensión o sostén en segundos.")
    elif tracking_type == Exercise.TrackingType.DISTANCE_DURATION:
        parts.append("Registrar distancia recorrida en metros y duración en segundos.")

    if is_unilateral:
        parts.append("Ejercicio unilateral: registrar repeticiones por lado e indicar el lado (izquierdo/derecho).")
    return " ".join(parts)


def can_view_exercise(user, exercise):
    if not user or not getattr(user, "is_authenticated", False):
        return False
    if not User.objects.filter(pk=user.pk, is_active=True).exists():
        return False
    if user.is_staff:
        return True
    if not exercise.is_active:
        return False
    return exercise.visibility == Exercise.Visibility.GLOBAL or exercise.created_by_id == user.pk


def can_edit_exercise(user, exercise):
    if not user or not getattr(user, "is_authenticated", False):
        return False
    if not User.objects.filter(pk=user.pk, is_active=True).exists():
        return False
    if user.is_staff:
        return True
    return (
        CoachProfile.objects.filter(pk=user.pk).exists()
        and exercise.visibility == Exercise.Visibility.PRIVATE
        and exercise.created_by_id == user.pk
    )


def can_create_exercises(user):
    if not user or not getattr(user, "is_authenticated", False):
        return False
    if not User.objects.filter(pk=user.pk, is_active=True).exists():
        return False
    return user.is_staff or CoachProfile.objects.filter(pk=user.pk).exists()


def get_visible_exercises_for_user(
    user,
    *,
    muscle_group_id=None,
    equipment_id=None,
    tracking_type=None,
    movement_pattern=None,
    search_query="",
):
    if not user or not getattr(user, "is_authenticated", False):
        return Exercise.objects.none()

    qs = Exercise.objects.select_related("primary_muscle_group", "parent_variant", "created_by").prefetch_related(
        "secondary_muscle_links__muscle_group",
        "equipment_links__equipment",
    )
    if not user.is_staff:
        qs = qs.filter(is_active=True).filter(
            Q(visibility=Exercise.Visibility.GLOBAL) | Q(created_by_id=user.pk)
        )

    if muscle_group_id:
        qs = qs.filter(
            Q(primary_muscle_group_id=muscle_group_id)
            | Q(secondary_muscle_links__muscle_group_id=muscle_group_id)
        )
    if equipment_id:
        qs = qs.filter(equipment_links__equipment_id=equipment_id)
    if tracking_type:
        qs = qs.filter(tracking_type=tracking_type)
    if movement_pattern:
        qs = qs.filter(movement_pattern=movement_pattern)
    if search_query:
        clean_q = search_query.strip()
        if clean_q:
            qs = qs.filter(
                Q(name__icontains=clean_q)
                | Q(description__icontains=clean_q)
                | Q(coaching_cues__icontains=clean_q)
            )
    return qs.distinct().order_by("name")


def _validate_variant_lineage(*, exercise_id, parent_variant, actor):
    if parent_variant is None:
        return
    if not can_view_exercise(actor, parent_variant):
        raise PermissionDenied("No tienes acceso al ejercicio base seleccionado.")
    if exercise_id is not None and parent_variant.pk == exercise_id:
        raise ValidationError("Un ejercicio no puede ser variante de sí mismo.")

    visited = {exercise_id} if exercise_id is not None else set()
    cursor = parent_variant
    depth = 0
    while cursor is not None:
        if cursor.pk in visited:
            raise ValidationError("La jerarquía de variantes no puede formar un ciclo.")
        visited.add(cursor.pk)
        depth += 1
        if depth > 20:
            raise ValidationError("La profundidad máxima de variantes es de 20 niveles.")
        cursor = cursor.parent_variant


def create_or_update_exercise(
    *,
    actor,
    instance=None,
    data,
    secondary_muscles=(),
    equipment_items=(),
):
    """Crea o edita un ejercicio validando compatibilidad de registro, variantes y visibilidad."""
    if not can_create_exercises(actor):
        raise PermissionDenied("Solo los entrenadores o administradores activos pueden gestionar ejercicios.")

    if instance is not None and not can_edit_exercise(actor, instance):
        raise PermissionDenied("No tienes permiso para modificar este ejercicio.")

    visibility = data.get("visibility") or (instance.visibility if instance else Exercise.Visibility.PRIVATE)
    if visibility == Exercise.Visibility.GLOBAL and not actor.is_staff:
        raise PermissionDenied("Solo un operador administrador puede publicar ejercicios globales.")

    tracking_type = data["tracking_type"]
    load_type = data["load_type"]
    if tracking_type == Exercise.TrackingType.REPS_LOAD and load_type == Exercise.LoadType.NONE:
        raise ValidationError("Un ejercicio de repeticiones y carga requiere seleccionar un tipo de carga distinto de 'Sin carga externa'.")
    if tracking_type == Exercise.TrackingType.REPS_ONLY and load_type == Exercise.LoadType.EXTERNAL_WEIGHT:
        raise ValidationError("Un ejercicio de solo repeticiones no puede usar carga externa en kg.")
    if tracking_type == Exercise.TrackingType.DISTANCE_DURATION and load_type in (
        Exercise.LoadType.EXTERNAL_WEIGHT,
        Exercise.LoadType.ASSISTED,
    ):
        raise ValidationError("Un ejercicio de distancia y duración no admite carga externa ni asistencia en kg.")

    primary_muscle = data["primary_muscle_group"]
    parent_variant = data.get("parent_variant")
    _validate_variant_lineage(
        exercise_id=instance.pk if instance is not None else None,
        parent_variant=parent_variant,
        actor=actor,
    )

    clean_secondary = []
    seen_muscles = set()
    for item in secondary_muscles:
        muscle = item["muscle_group"] if isinstance(item, dict) else item
        involvement = item.get("involvement_level", ExerciseSecondaryMuscle.InvolvementLevel.MEDIUM) if isinstance(item, dict) else ExerciseSecondaryMuscle.InvolvementLevel.MEDIUM
        if muscle.pk == primary_muscle.pk:
            raise ValidationError("El grupo muscular principal no debe repetirse como músculo secundario.")
        if muscle.pk not in seen_muscles:
            seen_muscles.add(muscle.pk)
            clean_secondary.append((muscle, involvement))

    clean_equipment = []
    seen_equipment = set()
    for item in equipment_items:
        eq = item["equipment"] if isinstance(item, dict) else item
        qty = item.get("quantity", 1) if isinstance(item, dict) else 1
        is_opt = item.get("is_optional", False) if isinstance(item, dict) else False
        notes = item.get("notes", "") if isinstance(item, dict) else ""
        if qty < 1:
            raise ValidationError("La cantidad de equipamiento debe ser mayor o igual a 1.")
        if eq.pk not in seen_equipment:
            seen_equipment.add(eq.pk)
            clean_equipment.append((eq, qty, is_opt, notes))

    is_unilateral = bool(data.get("is_unilateral", False))
    convention = (data.get("load_convention_note") or "").strip() or default_load_convention_note(
        tracking_type=tracking_type,
        load_type=load_type,
        is_unilateral=is_unilateral,
    )

    with transaction.atomic():
        exercise = instance or Exercise(created_by=actor)
        exercise.name = data["name"].strip()
        exercise.parent_variant = parent_variant
        exercise.primary_muscle_group = primary_muscle
        exercise.tracking_type = tracking_type
        exercise.load_type = load_type
        exercise.movement_pattern = data.get("movement_pattern", Exercise.MovementPattern.OTHER)
        exercise.mechanic_type = data.get("mechanic_type", Exercise.MechanicType.COMPOUND)
        exercise.force_type = data.get("force_type", Exercise.ForceType.DYNAMIC)
        exercise.difficulty_level = data.get("difficulty_level", Exercise.DifficultyLevel.INTERMEDIATE)
        exercise.is_unilateral = is_unilateral
        exercise.default_grip = (data.get("default_grip") or "").strip()
        exercise.default_stance = (data.get("default_stance") or "").strip()
        exercise.recommended_tempo = (data.get("recommended_tempo") or "").strip()
        exercise.load_convention_note = convention
        exercise.description = (data.get("description") or "").strip()
        exercise.setup_instructions = (data.get("setup_instructions") or "").strip()
        exercise.instructions = (data.get("instructions") or "").strip()
        exercise.coaching_cues = (data.get("coaching_cues") or "").strip()
        exercise.common_mistakes = (data.get("common_mistakes") or "").strip()
        exercise.safety_notes = (data.get("safety_notes") or "").strip()
        exercise.video_url = (data.get("video_url") or "").strip()
        exercise.visibility = visibility
        if "is_active" in data:
            exercise.is_active = bool(data["is_active"])
        exercise.save()

        ExerciseSecondaryMuscle.objects.filter(exercise=exercise).delete()
        for muscle, involvement in clean_secondary:
            ExerciseSecondaryMuscle.objects.create(
                exercise=exercise,
                muscle_group=muscle,
                involvement_level=involvement,
            )

        ExerciseEquipment.objects.filter(exercise=exercise).delete()
        for eq, qty, is_opt, notes in clean_equipment:
            ExerciseEquipment.objects.create(
                exercise=exercise,
                equipment=eq,
                quantity=qty,
                is_optional=is_opt,
                notes=notes,
            )
        return exercise


def seed_base_muscles_and_equipment(apps_registry=None):
    """Puebla de manera idempotente grupos musculares y equipamiento base."""
    mg_model = apps_registry.get_model("exercises", "MuscleGroup") if apps_registry else MuscleGroup
    eq_model = apps_registry.get_model("exercises", "Equipment") if apps_registry else Equipment

    for code, name, region, desc in DEFAULT_MUSCLE_GROUPS:
        mg_model.objects.get_or_create(
            code=code,
            defaults={"name": name, "body_region": region, "description": desc, "is_active": True},
        )
    for code, name, category, req_load, desc in DEFAULT_EQUIPMENTS:
        eq_model.objects.get_or_create(
            code=code,
            defaults={
                "name": name,
                "category": category,
                "requires_external_load": req_load,
                "description": desc,
                "is_active": True,
            },
        )


def _build_video_search_url(exercise_name):
    from urllib.parse import quote_plus

    q = quote_plus(f"tecnica {exercise_name} ejercicio")
    return f"https://www.youtube.com/results?search_query={q}"[:200]


def seed_default_exercises_for_operator(operator_user):
    """Crea un catálogo inicial rico de ejercicios globales atribuido a un usuario operador/entrenador."""
    seed_base_muscles_and_equipment()
    muscles = {m.code: m for m in MuscleGroup.objects.all()}
    equipments = {e.code: e for e in Equipment.objects.all()}

    base_catalog = [
        {
            "name": "Press de banca con barra",
            "primary": "chest",
            "secondary": [("triceps", "high"), ("shoulders", "medium")],
            "equipment": [("barbell", 1, False), ("bench", 1, False)],
            "tracking_type": Exercise.TrackingType.REPS_LOAD,
            "load_type": Exercise.LoadType.EXTERNAL_WEIGHT,
            "movement_pattern": Exercise.MovementPattern.HORIZONTAL_PUSH,
            "mechanic_type": Exercise.MechanicType.COMPOUND,
            "force_type": Exercise.ForceType.PUSH,
            "difficulty_level": Exercise.DifficultyLevel.INTERMEDIATE,
            "is_unilateral": False,
            "default_grip": "Prono algo más ancho que los hombros",
            "default_stance": "Pies firmes en el suelo, retracción escapular",
            "recommended_tempo": "2-1-1-0",
            "description": "Empuje horizontal básico en banco plano para desarrollo de fuerza e hipertrofia del tren superior.",
            "setup_instructions": "Alinear los ojos bajo la barra, juntar escápulas hacia atrás y abajo, apoyar glúteos y pies con firmeza.",
            "instructions": "Bajar la barra controlada hasta tocar la línea inferior del pecho y empujar en trayectoria diagonal leve hacia los soportes.",
            "coaching_cues": "Muñecas neutras; codos a 45° del torso; mantener tensión en pies.",
            "common_mistakes": "Rebotar la barra en el pecho, abrir los codos a 90°, despegar los glúteos.",
            "safety_notes": "Utilizar topes de seguridad o acompañante en cargas submáximas.",
        },
        {
            "name": "Sentadilla trasera con barra",
            "primary": "quadriceps",
            "secondary": [("glutes", "high"), ("core", "stabilizer"), ("hamstrings", "medium")],
            "equipment": [("barbell", 1, False)],
            "tracking_type": Exercise.TrackingType.REPS_LOAD,
            "load_type": Exercise.LoadType.EXTERNAL_WEIGHT,
            "movement_pattern": Exercise.MovementPattern.SQUAT,
            "mechanic_type": Exercise.MechanicType.COMPOUND,
            "force_type": Exercise.ForceType.PUSH,
            "difficulty_level": Exercise.DifficultyLevel.INTERMEDIATE,
            "is_unilateral": False,
            "default_grip": "Simétrico cerrado sobre trapecios",
            "default_stance": "Anchura de hombros, puntas de pies 10–20° hacia afuera",
            "recommended_tempo": "3-0-1-0",
            "description": "Patrón fundamental de flexión simultánea de rodilla y cadera con barra sobre la espalda.",
            "setup_instructions": "Apoyar la barra sobre trapecios, respirar hacia el abdomen (bracing) antes de descender.",
            "instructions": "Descender controladamente rompiendo el paralelo según movilidad individual y subir empujando todo el pie contra el suelo.",
            "coaching_cues": "Rodillas siguen la línea de los dedos; pecho firme; mantener presión intraabdominal.",
            "common_mistakes": "Colapso interno de rodillas (valgo), levantar talones, perder neutralidad lumbar.",
            "safety_notes": "Ajustar pines de seguridad en jaula a la altura inferior del recorrido.",
        },
        {
            "name": "Zancada búlgara con mancuernas",
            "primary": "quadriceps",
            "secondary": [("glutes", "high"), ("core", "stabilizer")],
            "equipment": [("dumbbell", 2, False), ("bench", 1, False)],
            "tracking_type": Exercise.TrackingType.REPS_LOAD,
            "load_type": Exercise.LoadType.EXTERNAL_WEIGHT,
            "movement_pattern": Exercise.MovementPattern.LUNGE_UNILATERAL,
            "mechanic_type": Exercise.MechanicType.COMPOUND,
            "force_type": Exercise.ForceType.PUSH,
            "difficulty_level": Exercise.DifficultyLevel.INTERMEDIATE,
            "is_unilateral": True,
            "default_grip": "Neutro con mancuernas a los costados",
            "default_stance": "Pie delantero firme y empeine trasero apoyado en banco",
            "recommended_tempo": "2-1-1-0",
            "description": "Ejercicio unilateral de pierna para fuerza, simetría y estabilidad de cadera.",
            "setup_instructions": "Colocar el empeine trasero sobre el banco y dar un paso cómodo hacia adelante con la pierna de trabajo.",
            "instructions": "Descender flexionando rodilla y cadera delantera hasta que el muslo quede paralelo y empujar con la pierna delantera.",
            "coaching_cues": "Registrar la suma de ambas mancuernas; contar repeticiones por cada pierna.",
            "common_mistakes": "Empujar con el pie trasero, paso demasiado corto o largo, perder alineación de rodilla.",
            "safety_notes": "Si hay inestabilidad, comenzar sin peso o cerca de un soporte fijo.",
        },
        {
            "name": "Dominadas pronas",
            "primary": "back_lats",
            "secondary": [("biceps", "high"), ("core", "stabilizer")],
            "equipment": [("pullup_bar", 1, False)],
            "tracking_type": Exercise.TrackingType.REPS_LOAD,
            "load_type": Exercise.LoadType.BODYWEIGHT,
            "movement_pattern": Exercise.MovementPattern.VERTICAL_PULL,
            "mechanic_type": Exercise.MechanicType.COMPOUND,
            "force_type": Exercise.ForceType.PULL,
            "difficulty_level": Exercise.DifficultyLevel.INTERMEDIATE,
            "is_unilateral": False,
            "default_grip": "Prono algo más ancho que los hombros",
            "default_stance": "Cuerpo en suspensión activa (hollow)",
            "recommended_tempo": "2-0-1-1",
            "description": "Tracción vertical con peso corporal para dorsal ancho y cintura escapular.",
            "setup_instructions": "Colgarse con codos extendidos y deprimir los hombros antes de tirar.",
            "instructions": "Llevar los codos hacia abajo y el pecho hacia la barra hasta superar la barbilla y descender con control.",
            "coaching_cues": "Sacar pecho hacia la barra; evitar balanceo de piernas.",
            "common_mistakes": "Acortar la extensión inferior, encoger hombros hacia las orejas.",
            "safety_notes": "Si no se alcanzan repeticiones limpias, usar la variante asistida.",
        },
        {
            "name": "Dominadas asistidas en máquina",
            "primary": "back_lats",
            "secondary": [("biceps", "high"), ("core", "stabilizer")],
            "equipment": [("assisted_machine", 1, False)],
            "tracking_type": Exercise.TrackingType.REPS_LOAD,
            "load_type": Exercise.LoadType.ASSISTED,
            "movement_pattern": Exercise.MovementPattern.VERTICAL_PULL,
            "mechanic_type": Exercise.MechanicType.COMPOUND,
            "force_type": Exercise.ForceType.PULL,
            "difficulty_level": Exercise.DifficultyLevel.BEGINNER,
            "is_unilateral": False,
            "default_grip": "Prono o neutro según agarre disponible",
            "default_stance": "Rodillas o pies apoyados en plataforma de asistencia",
            "recommended_tempo": "2-0-1-1",
            "description": "Progresión guiada de tracción vertical registrando el contrapeso de asistencia en kg positivos.",
            "setup_instructions": "Seleccionar los kg de contrapeso positivos y subir con control a la plataforma.",
            "instructions": "Traccionar hasta llevar el pecho hacia la barra y descender sin dejar caer el bloque de placas.",
            "coaching_cues": "Menor carga de asistencia implica mayor exigencia real.",
            "common_mistakes": "Bajar demasiado rápido perdiendo el control de la plataforma.",
            "safety_notes": "Asegurar la plataforma antes de bajar del equipo.",
        },
        {
            "name": "Plancha abdominal frontal",
            "primary": "core",
            "secondary": [("shoulders", "stabilizer"), ("glutes", "stabilizer")],
            "equipment": [("bodyweight_floor", 1, False)],
            "tracking_type": Exercise.TrackingType.DURATION,
            "load_type": Exercise.LoadType.NONE,
            "movement_pattern": Exercise.MovementPattern.CORE_STABILITY,
            "mechanic_type": Exercise.MechanicType.ISOMETRIC,
            "force_type": Exercise.ForceType.STATIC,
            "difficulty_level": Exercise.DifficultyLevel.BEGINNER,
            "is_unilateral": False,
            "default_grip": "Antebrazos apoyados paralelos",
            "default_stance": "Puntas de pies a anchura de cadera",
            "recommended_tempo": "Isométrico",
            "description": "Ejercicio isométrico de anti-extensión lumbar para estabilidad de zona media.",
            "setup_instructions": "Apoyar antebrazos bajo los hombros, alinear cabeza, tronco y pelvis.",
            "instructions": "Mantener abdomen y glúteos contraídos durante la duración prescrita respirando con ritmo constante.",
            "coaching_cues": "Empujar el suelo con los antebrazos; evitar que la cadera caiga.",
            "common_mistakes": "Hiperextender la zona lumbar o elevar en exceso la cadera.",
            "safety_notes": "Detener la serie si se pierde la alineación lumbar.",
        },
        {
            "name": "Remo en ergómetro",
            "primary": "full_body",
            "secondary": [("back_lats", "medium"), ("quadriceps", "medium")],
            "equipment": [("erg_rower", 1, False)],
            "tracking_type": Exercise.TrackingType.DISTANCE_DURATION,
            "load_type": Exercise.LoadType.NONE,
            "movement_pattern": Exercise.MovementPattern.LOCOMOTION_CARDIO,
            "mechanic_type": Exercise.MechanicType.DYNAMIC_CARDIO,
            "force_type": Exercise.ForceType.DYNAMIC,
            "difficulty_level": Exercise.DifficultyLevel.BEGINNER,
            "is_unilateral": False,
            "default_grip": "Prono relajado sobre el maneral",
            "default_stance": "Pies asegurados con correas a la altura media del pie",
            "recommended_tempo": "Continuo",
            "description": "Trabajo cíclico cardiorrespiratorio con registro de metros y segundos.",
            "setup_instructions": "Ajustar las correas y la resistencia del ventilador según protocolo.",
            "instructions": "Impulsar primero con piernas, inclinar ligeramente el tronco y finalizar el tirón con brazos hacia el abdomen.",
            "coaching_cues": "Secuencia: piernas–tronco–brazos al tirar; brazos–tronco–piernas al volver.",
            "common_mistakes": "Tirar con los brazos antes de extender las piernas.",
            "safety_notes": "Mantener espalda neutra durante toda la palada.",
        },
    ]

    created = []
    bench_exercise = None
    for item in base_catalog:
        ex, _ = Exercise.objects.get_or_create(
            name=item["name"],
            visibility=Exercise.Visibility.GLOBAL,
            defaults={
                "primary_muscle_group": muscles[item["primary"]],
                "tracking_type": item["tracking_type"],
                "load_type": item["load_type"],
                "movement_pattern": item["movement_pattern"],
                "mechanic_type": item["mechanic_type"],
                "force_type": item["force_type"],
                "difficulty_level": item["difficulty_level"],
                "is_unilateral": item["is_unilateral"],
                "default_grip": item["default_grip"],
                "default_stance": item["default_stance"],
                "recommended_tempo": item["recommended_tempo"],
                "load_convention_note": default_load_convention_note(
                    tracking_type=item["tracking_type"],
                    load_type=item["load_type"],
                    is_unilateral=item["is_unilateral"],
                ),
                "description": item["description"],
                "setup_instructions": item["setup_instructions"],
                "instructions": item["instructions"],
                "coaching_cues": item["coaching_cues"],
                "common_mistakes": item["common_mistakes"],
                "safety_notes": item["safety_notes"],
                "video_url": (item.get("video_url") or _build_video_search_url(item["name"]))[:200],
                "created_by": operator_user,
                "is_active": True,
            },
        )
        for sec_code, inv in item["secondary"]:
            ExerciseSecondaryMuscle.objects.get_or_create(
                exercise=ex,
                muscle_group=muscles[sec_code],
                defaults={"involvement_level": inv},
            )
        for eq_code, qty, is_opt in item["equipment"]:
            ExerciseEquipment.objects.get_or_create(
                exercise=ex,
                equipment=equipments[eq_code],
                defaults={"quantity": qty, "is_optional": is_opt},
            )
        created.append(ex)
        if ex.name == "Press de banca con barra":
            bench_exercise = ex

    if bench_exercise is not None:
        variant, _ = Exercise.objects.get_or_create(
            name="Press de banca con agarre estrecho",
            visibility=Exercise.Visibility.GLOBAL,
            defaults={
                "parent_variant": bench_exercise,
                "primary_muscle_group": muscles["triceps"],
                "tracking_type": Exercise.TrackingType.REPS_LOAD,
                "load_type": Exercise.LoadType.EXTERNAL_WEIGHT,
                "movement_pattern": Exercise.MovementPattern.HORIZONTAL_PUSH,
                "mechanic_type": Exercise.MechanicType.COMPOUND,
                "force_type": Exercise.ForceType.PUSH,
                "difficulty_level": Exercise.DifficultyLevel.INTERMEDIATE,
                "is_unilateral": False,
                "default_grip": "Prono al ancho de hombros",
                "default_stance": "Pies firmes, retracción escapular",
                "recommended_tempo": "2-1-1-0",
                "load_convention_note": default_load_convention_note(
                    tracking_type=Exercise.TrackingType.REPS_LOAD,
                    load_type=Exercise.LoadType.EXTERNAL_WEIGHT,
                    is_unilateral=False,
                ),
                "description": "Variante de press de banca enfocada en tríceps y bloqueo del empuje.",
                "instructions": "Descender la barra manteniendo los codos más pegados al torso que en el press convencional.",
                "video_url": _build_video_search_url("Press de banca con agarre estrecho"),
                "created_by": operator_user,
                "is_active": True,
            },
        )
        ExerciseSecondaryMuscle.objects.get_or_create(
            exercise=variant,
            muscle_group=muscles["chest"],
            defaults={"involvement_level": ExerciseSecondaryMuscle.InvolvementLevel.HIGH},
        )
        ExerciseEquipment.objects.get_or_create(
            exercise=variant,
            equipment=equipments["barbell"],
            defaults={"quantity": 1, "is_optional": False},
        )
        ExerciseEquipment.objects.get_or_create(
            exercise=variant,
            equipment=equipments["bench"],
            defaults={"quantity": 1, "is_optional": False},
        )
        created.append(variant)
    return created


_ASSISTED_RE = re.compile(r"\basistid[oa]s?\b", re.IGNORECASE)
_CABLE_RE = re.compile(r"\b(polea|cable|cuerda|jal[oó]n|face\s+pull)\b", re.IGNORECASE)
_SMITH_RE = re.compile(r"\b(multipower|smith)\b", re.IGNORECASE)
_MACHINE_RE = re.compile(
    r"\b(m[aá]quina|maquina|prensa|pec\s+deck|hack|p[eé]ndulo|pendulum|palanca)\b",
    re.IGNORECASE,
)
_EZ_BAR_RE = re.compile(r"\b(barra\s+z|barra\s+ez|ez[\s-]bar)\b", re.IGNORECASE)
_TRAP_BAR_RE = re.compile(r"\b(barra\s+hexagonal|trap[\s-]bar)\b", re.IGNORECASE)
_DUMBBELL_RE = re.compile(r"\b(mancuerna|mancuernas|dumbbell)\b", re.IGNORECASE)
_KETTLEBELL_RE = re.compile(r"\b(kettlebell|pesa\s+rusa)\b", re.IGNORECASE)
_MED_BALL_RE = re.compile(r"\b(bal[oó]n\s+medicinal|medicine\s+ball|slam\s+ball)\b", re.IGNORECASE)
_OTHER_BAR_OR_PLATE_RE = re.compile(
    r"\b(barra|landmine|predicador|scott|yoke|wrist\s+roller|disco|discos|lastrad[oa]s?|con\s+peso(?!\s+corporal))\b",
    re.IGNORECASE,
)
_BODYWEIGHT_BAR_OR_SLIDER_RE = re.compile(
    r"\b(colgad[oa]\s+en\s+barra|barra\s+fija|barra\s+de\s+dominadas|discos?\s+deslizantes?)\b",
    re.IGNORECASE,
)


def infer_external_equipment_and_tracking(name, current_tracking="reps_only", current_load="bodyweight"):
    """Detecta tipo de registro, carga y equipamiento real a partir del nombre del ejercicio."""
    if current_tracking != "reps_only":
        return current_tracking, current_load, None

    text = (name or "").strip()
    if not text:
        return current_tracking, current_load, None

    if _ASSISTED_RE.search(text):
        return "reps_load", "assisted", "assisted_machine"
    if _CABLE_RE.search(text):
        return "reps_load", "external_weight", "cable_machine"
    if _SMITH_RE.search(text):
        return "reps_load", "external_weight", "smith_machine"
    if _MACHINE_RE.search(text):
        return "reps_load", "external_weight", "guided_machine"
    if _EZ_BAR_RE.search(text):
        return "reps_load", "external_weight", "ez_bar"
    if _TRAP_BAR_RE.search(text):
        return "reps_load", "external_weight", "trap_bar"
    if _DUMBBELL_RE.search(text):
        return "reps_load", "external_weight", "dumbbell"
    if _KETTLEBELL_RE.search(text):
        return "reps_load", "external_weight", "kettlebell"
    if _MED_BALL_RE.search(text):
        return "reps_load", "external_weight", "medicine_ball"
    if _OTHER_BAR_OR_PLATE_RE.search(text) and not _BODYWEIGHT_BAR_OR_SLIDER_RE.search(text):
        return "reps_load", "external_weight", "barbell"

    return current_tracking, current_load, None


def _normalize_tracking_and_load(tracking_type, load_type):
    if tracking_type not in Exercise.TrackingType.values:
        tracking_type = Exercise.TrackingType.REPS_LOAD
    if load_type not in Exercise.LoadType.values:
        load_type = Exercise.LoadType.EXTERNAL_WEIGHT
    if tracking_type == Exercise.TrackingType.REPS_LOAD and load_type == Exercise.LoadType.NONE:
        load_type = Exercise.LoadType.BODYWEIGHT
    elif tracking_type == Exercise.TrackingType.REPS_ONLY and load_type == Exercise.LoadType.EXTERNAL_WEIGHT:
        load_type = Exercise.LoadType.BODYWEIGHT
    elif tracking_type == Exercise.TrackingType.DISTANCE_DURATION and load_type in (
        Exercise.LoadType.EXTERNAL_WEIGHT,
        Exercise.LoadType.ASSISTED,
    ):
        load_type = Exercise.LoadType.NONE
    return tracking_type, load_type


def import_exercises_catalog_from_json(*, actor=None, json_path=None, limit=None):
    """Importa masivamente ejercicios globales con metadatos biomecánicos y video desde JSON."""
    if actor is None:
        actor = (
            User.objects.filter(is_active=True, is_staff=True).order_by("created_at").first()
            or User.objects.filter(is_active=True).order_by("created_at").first()
        )
    if actor is None:
        raise ValidationError("Debe existir al menos un usuario activo para atribuir los ejercicios globales.")

    target_path = Path(json_path) if json_path else Path(__file__).resolve().parent / "data" / "exercises_catalog.json"
    entries = json.loads(target_path.read_text(encoding="utf-8"))
    if limit is not None:
        entries = entries[: int(limit)]

    seed_base_muscles_and_equipment()
    muscles = {m.code: m for m in MuscleGroup.objects.all()}
    equipments = {e.code: e for e in Equipment.objects.all()}

    created_count = 0
    updated_count = 0

    with transaction.atomic():
        existing_by_name = {
            ex.name.strip().lower(): ex
            for ex in Exercise.objects.filter(visibility=Exercise.Visibility.GLOBAL)
        }

        for raw in entries:
            name = (raw.get("name") or "").strip()[:150]
            if not name:
                continue

            primary_code = raw.get("primary_muscle") or "full_body"
            primary_mg = muscles.get(primary_code) or muscles["full_body"]

            tracking_type, load_type = _normalize_tracking_and_load(
                raw.get("tracking_type") or Exercise.TrackingType.REPS_LOAD,
                raw.get("load_type") or Exercise.LoadType.EXTERNAL_WEIGHT,
            )
            tracking_type, load_type, inferred_eq_code = infer_external_equipment_and_tracking(
                name, tracking_type, load_type
            )
            pattern = raw.get("movement_pattern")
            if pattern not in Exercise.MovementPattern.values:
                pattern = Exercise.MovementPattern.OTHER
            mechanic = raw.get("mechanic_type")
            if mechanic not in Exercise.MechanicType.values:
                mechanic = Exercise.MechanicType.COMPOUND
            force = raw.get("force_type")
            if force not in Exercise.ForceType.values:
                force = Exercise.ForceType.DYNAMIC
            difficulty = raw.get("difficulty_level")
            if difficulty not in Exercise.DifficultyLevel.values:
                difficulty = Exercise.DifficultyLevel.INTERMEDIATE
            is_unilateral = bool(raw.get("is_unilateral", False))

            video_url = (raw.get("video_url") or _build_video_search_url(name)).strip()[:200]
            convention = (raw.get("load_convention_note") or "").strip() or default_load_convention_note(
                tracking_type=tracking_type,
                load_type=load_type,
                is_unilateral=is_unilateral,
            )

            defaults = {
                "name": name,
                "primary_muscle_group": primary_mg,
                "tracking_type": tracking_type,
                "load_type": load_type,
                "movement_pattern": pattern,
                "mechanic_type": mechanic,
                "force_type": force,
                "difficulty_level": difficulty,
                "is_unilateral": is_unilateral,
                "default_grip": (raw.get("default_grip") or "").strip()[:120],
                "default_stance": (raw.get("default_stance") or "").strip()[:120],
                "recommended_tempo": (raw.get("recommended_tempo") or "").strip()[:32],
                "load_convention_note": convention,
                "description": (raw.get("description") or "").strip(),
                "setup_instructions": (raw.get("setup_instructions") or "").strip(),
                "instructions": (raw.get("instructions") or "").strip(),
                "coaching_cues": (raw.get("coaching_cues") or "").strip(),
                "common_mistakes": (raw.get("common_mistakes") or "").strip(),
                "safety_notes": (raw.get("safety_notes") or "").strip(),
                "video_url": video_url,
                "visibility": Exercise.Visibility.GLOBAL,
                "is_active": True,
            }

            ex = existing_by_name.get(name.lower())
            if ex is None:
                ex = Exercise.objects.create(created_by=actor, **defaults)
                existing_by_name[name.lower()] = ex
                created_count += 1
            else:
                for field, val in defaults.items():
                    setattr(ex, field, val)
                ex.save()
                updated_count += 1

            # Sincronizar músculos secundarios sin repetir el primario
            seen_sec = set()
            ExerciseSecondaryMuscle.objects.filter(exercise=ex).delete()
            sec_objs = []
            for sec_item in raw.get("secondary_muscles") or []:
                if isinstance(sec_item, dict):
                    s_code = sec_item.get("code")
                    inv = sec_item.get("involvement") or ExerciseSecondaryMuscle.InvolvementLevel.MEDIUM
                else:
                    s_code = str(sec_item)
                    inv = ExerciseSecondaryMuscle.InvolvementLevel.MEDIUM
                if s_code in muscles and s_code != primary_mg.code and s_code not in seen_sec:
                    seen_sec.add(s_code)
                    if inv not in ExerciseSecondaryMuscle.InvolvementLevel.values:
                        inv = ExerciseSecondaryMuscle.InvolvementLevel.MEDIUM
                    sec_objs.append(
                        ExerciseSecondaryMuscle(exercise=ex, muscle_group=muscles[s_code], involvement_level=inv)
                    )
            if sec_objs:
                ExerciseSecondaryMuscle.objects.bulk_create(sec_objs)

            # Sincronizar equipamiento
            raw_eqs = list(raw.get("equipment") or [])
            if inferred_eq_code and inferred_eq_code not in raw_eqs:
                raw_eqs = [eq for eq in raw_eqs if eq != "bodyweight_floor"] + [inferred_eq_code]
            seen_eq = set()
            ExerciseEquipment.objects.filter(exercise=ex).delete()
            eq_objs = []
            for eq_code in raw_eqs:
                if eq_code in equipments and eq_code not in seen_eq:
                    seen_eq.add(eq_code)
                    eq_objs.append(ExerciseEquipment(exercise=ex, equipment=equipments[eq_code], quantity=1))
            if eq_objs:
                ExerciseEquipment.objects.bulk_create(eq_objs)

    return {"created": created_count, "updated": updated_count, "total_in_json": len(entries)}
