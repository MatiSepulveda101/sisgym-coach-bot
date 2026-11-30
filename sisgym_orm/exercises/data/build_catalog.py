"""Genera c:\\sisgym\\exercises\\data\\exercises_catalog.json combinando datasets públicos y catálogo curado en español."""

import html
import json
from pathlib import Path
import re
from urllib.parse import quote_plus
import urllib.request

OUTPUT_PATH = Path(__file__).resolve().parent / "exercises_catalog.json"
FREE_EX_DB_URL = "https://raw.githubusercontent.com/yuhonas/free-exercise-db/main/dist/exercises.json"
WGER_BASE_URL = "https://wger.de/api/v2/exerciseinfo/?limit=100"

MUSCLE_MAP = {
    "chest": "chest",
    "lats": "back_lats",
    "middle back": "back_lats",
    "traps": "upper_back_traps",
    "neck": "upper_back_traps",
    "shoulders": "shoulders",
    "biceps": "biceps",
    "triceps": "triceps",
    "forearms": "forearms",
    "quadriceps": "quadriceps",
    "hamstrings": "hamstrings",
    "glutes": "glutes",
    "adductors": "adductors",
    "abductors": "abductors",
    "calves": "calves",
    "abdominals": "core",
    "lower back": "lower_back",
}

WGER_MUSCLE_MAP = {
    "Pectoralis major": "chest",
    "Latissimus dorsi": "back_lats",
    "Trapezius": "upper_back_traps",
    "Anterior deltoid": "shoulders",
    "Biceps brachii": "biceps",
    "Brachialis": "biceps",
    "Triceps brachii": "triceps",
    "Quadiceps femoris": "quadriceps",
    "Quadriceps femoris": "quadriceps",
    "Biceps femoris": "hamstrings",
    "Gluteus maximus": "glutes",
    "Gastrocnemius": "calves",
    "Soleus": "calves",
    "Rectus abdominis": "core",
    "Obliquus externus abdominis": "core",
    "Serratus anterior": "core",
}

EQUIP_MAP = {
    "barbell": "barbell",
    "e-z curl bar": "ez_bar",
    "dumbbell": "dumbbell",
    "kettlebells": "kettlebell",
    "cable": "cable_machine",
    "machine": "guided_machine",
    "bands": "resistance_band",
    "medicine ball": "medicine_ball",
    "exercise ball": "stability_ball",
    "foam roll": "foam_roller",
    "body only": "bodyweight_floor",
    "other": "bodyweight_floor",
    "none": "bodyweight_floor",
}

WGER_EQUIP_MAP = {
    "Barbell": "barbell",
    "SZ-Bar": "ez_bar",
    "Dumbbell": "dumbbell",
    "Kettlebell": "kettlebell",
    "Cable": "cable_machine",
    "Gym mat": "bodyweight_floor",
    "Bench": "bench",
    "Incline bench": "bench",
    "Pull-up bar": "pullup_bar",
    "Swiss Ball": "stability_ball",
    "none (bodyweight exercise)": "bodyweight_floor",
    "Resistance band": "resistance_band",
}

FORCE_MAP = {
    "push": "push",
    "pull": "pull",
    "static": "static",
}

MECH_MAP = {
    "compound": "compound",
    "isolation": "isolation",
}

LEVEL_MAP = {
    "beginner": "beginner",
    "intermediate": "intermediate",
    "expert": "advanced",
}

# Diccionario de términos frecuentes para traducir nombres del inglés al español de forma legible
TERM_REPLACEMENTS = [
    ("3/4 Sit-Up", "Abdominal 3/4"),
    ("2 Handed Kettlebell Swing", "Swing con kettlebell a dos manos"),
    ("2 Handed", "a dos manos"),
    ("Two-Arm", "a dos brazos"),
    ("Two Arm", "a dos brazos"),
    ("Alternating", "alternado"),
    ("Alternate", "alterno"),
    ("Barbell", "con barra"),
    ("Dumbbell", "con mancuernas"),
    ("Kettlebell", "con kettlebell"),
    ("Cable", "en polea"),
    ("Machine", "en máquina"),
    ("Smith Machine", "en Multipower"),
    ("EZ-Bar", "con barra Z"),
    ("Band", "con banda elástica"),
    ("Bodyweight", "con peso corporal"),
    ("One-Arm", "unilateral"),
    ("One Arm", "unilateral"),
    ("Single-Arm", "unilateral"),
    ("Single Arm", "unilateral"),
    ("Single-Leg", "a una pierna"),
    ("Single Leg", "a una pierna"),
    ("One-Legged", "a una pierna"),
    ("Bent-Over", "inclinado"),
    ("Bent Over", "inclinado"),
    ("Wide-Grip", "agarre ancho"),
    ("Wide Grip", "agarre ancho"),
    ("Close-Grip", "agarre estrecho"),
    ("Close Grip", "agarre estrecho"),
    ("Reverse-Grip", "agarre supino"),
    ("Reverse Grip", "agarre supino"),
    ("Seated", "sentado"),
    ("Standing", "de pie"),
    ("Lying", "tumbado"),
    ("Incline", "inclinado"),
    ("Decline", "declinado"),
    ("Bench Press", "Press de banca"),
    ("Shoulder Press", "Press de hombro"),
    ("Overhead Press", "Press militar"),
    ("Squat", "Sentadilla"),
    ("Front Squat", "Sentadilla frontal"),
    ("Deadlift", "Peso muerto"),
    ("Romanian Deadlift", "Peso muerto rumano"),
    ("Stiff-Legged Deadlift", "Peso muerto piernas rígidas"),
    ("Lunge", "Zancada"),
    ("Split Squat", "Sentadilla búlgara / Split"),
    ("Pull-Up", "Dominada"),
    ("Chin-Up", "Dominada supina"),
    ("Lat Pulldown", "Jalón al pecho"),
    ("Pulldown", "Jalón"),
    ("Pushdown", "Extensión en polea"),
    ("Row", "Remo"),
    ("Bicep Curl", "Curl de bíceps"),
    ("Hammer Curl", "Curl martillo"),
    ("Curl", "Curl"),
    ("Triceps Extension", "Extensión de tríceps"),
    ("Skullcrusher", "Press francés"),
    ("Lateral Raise", "Elevación lateral"),
    ("Front Raise", "Elevación frontal"),
    ("Flyes", "Aperturas"),
    ("Flye", "Aperturas"),
    ("Shrug", "Encogimiento"),
    ("Calf Raise", "Elevación de talones"),
    ("Hip Thrust", "Empuje de cadera (Hip Thrust)"),
    ("Glute Bridge", "Puente de glúteo"),
    ("Leg Press", "Prensa de piernas"),
    ("Leg Extension", "Extensión de cuádriceps"),
    ("Leg Curl", "Curl femoral"),
    ("Plank", "Plancha"),
    ("Crunch", "Encogimiento abdominal"),
    ("Sit-Up", "Abdominal completo"),
    ("Stretch", "Estiramiento"),
    ("Foam Roll", "Liberación miofascial"),
    ("Dip", "Fondos"),
    ("Push-Up", "Flexión"),
    ("Pushup", "Flexión"),
    ("Clean", "Cargada"),
    ("Snatch", "Arrancada"),
    ("Swing", "Balanceo (Swing)"),
]


def _video_search_url(name):
    q = quote_plus(f"tecnica {name} ejercicio")
    return f"https://www.youtube.com/results?search_query={q}"[:200]


def _strip_html(raw_html):
    text = re.sub(r"<[^>]+>", " ", html.unescape(raw_html or ""))
    return re.sub(r"\s+", " ", text).strip()


def _translate_title(en_name):
    out = en_name.strip()
    for src, dst in sorted(TERM_REPLACEMENTS, key=lambda kv: len(kv[0]), reverse=True):
        out = re.sub(rf"\b{re.escape(src)}\b", dst, out, flags=re.IGNORECASE)
    out = re.sub(r"\s+", " ", out).strip()
    if out:
        out = out[0].upper() + out[1:]
    return out[:150]


def _infer_pattern(name, primary, category, force):
    lower = name.lower()
    if category in ("stretching",) or "stretch" in lower or "estiramiento" in lower or "foam" in lower:
        return "mobility_warmup"
    if category == "cardio" or any(w in lower for w in ("run", "sprint", "bike", "row erg", "jump rope", "burpee", "skater")):
        return "locomotion_cardio"
    if "carry" in lower or "farmer" in lower or "walk" in lower:
        return "carry"
    if primary == "chest" or "bench press" in lower or "push-up" in lower or "pushup" in lower or "dip" in lower:
        return "horizontal_push"
    if primary == "shoulders" and force == "push":
        return "vertical_push"
    if primary == "back_lats" or "row" in lower or "remo" in lower:
        return "vertical_pull" if any(k in lower for k in ("pullup", "pull-up", "chin", "pulldown", "dominada", "jalón")) else "horizontal_pull"
    if primary == "upper_back_traps" and force == "pull":
        return "horizontal_pull"
    if primary == "quadriceps":
        if any(k in lower for k in ("lunge", "split", "step", "zancada", "búlgara")):
            return "lunge_unilateral"
        if any(k in lower for k in ("extension", "extensión")):
            return "isolation_leg"
        return "squat"
    if primary in ("hamstrings", "glutes", "lower_back"):
        if any(k in lower for k in ("deadlift", "peso muerto", "good morning", "rdl", "hip thrust", "bridge", "swing", "hyperextension")):
            return "hinge"
        return "isolation_leg"
    if primary in ("biceps", "triceps", "forearms"):
        return "isolation_arm"
    if primary in ("calves", "adductors", "abductors"):
        return "isolation_leg"
    if primary == "core":
        return "core_stability" if force == "static" or "plank" in lower or "plancha" in lower else "core_flexion"
    return "other"


def _infer_tracking_and_load(name, equip_code, category, force):
    lower = name.lower()
    if category == "cardio":
        return "distance_duration", "none"
    if category == "stretching" or force == "static" or any(k in lower for k in ("plank", "plancha", "hold", "sostén", "isom")):
        return "duration", "none"
    if equip_code == "assisted_machine" or re.search(r"\basistid[oa]s?\b", lower):
        return "reps_load", "assisted"
    if equip_code == "bodyweight_floor":
        if any(k in lower for k in ("dominada", "fondo", "pull-up", "chin-up", "dip")):
            return "reps_load", "bodyweight"
        if re.search(
            r"\b(polea|cable|cuerda|jal[oó]n|face\s+pull|multipower|smith|m[aá]quina|maquina|prensa|pec\s+deck|hack|p[eé]ndulo|pendulum|palanca|mancuerna|mancuernas|dumbbell|kettlebell|pesa\s+rusa|bal[oó]n\s+medicinal|barra\s+z|barra\s+ez|hexagonal|trap\s+bar)\b",
            lower,
        ):
            return "reps_load", "external_weight"
        return "reps_only", "bodyweight"
    if equip_code in ("resistance_band", "stability_ball", "foam_roller"):
        return "reps_only", "bodyweight"
    return "reps_load", "external_weight"


def _infer_unilateral(name):
    lower = name.lower()
    return any(
        token in lower
        for token in (
            "unilateral",
            "one-arm",
            "one arm",
            "single-arm",
            "single arm",
            "single-leg",
            "single leg",
            "one-leg",
            "a un brazo",
            "a una mano",
            "a una pierna",
            "alternado",
            "alterno",
            "alternating",
            "búlgara",
            "zancada",
            "lunge",
        )
    )


def _curated_spanish_exercises():
    """Catálogo esencial curado de gimnasio moderno, Top Set + Back-off y variantes en polea/máquina."""
    specs = [
        # Pectoral
        ("Press de banca con barra", "chest", ["triceps", "shoulders"], ["barbell", "bench"], "reps_load", "external_weight", "horizontal_push", "compound", "push", "intermediate", False, "2-1-1-0"),
        ("Press de banca inclinado con barra", "chest", ["shoulders", "triceps"], ["barbell", "bench"], "reps_load", "external_weight", "horizontal_push", "compound", "push", "intermediate", False, "2-1-1-0"),
        ("Press de banca inclinado con mancuernas", "chest", ["shoulders", "triceps"], ["dumbbell", "bench"], "reps_load", "external_weight", "horizontal_push", "compound", "push", "intermediate", False, "3-1-1-0"),
        ("Press de banca plano con mancuernas", "chest", ["triceps", "shoulders"], ["dumbbell", "bench"], "reps_load", "external_weight", "horizontal_push", "compound", "push", "intermediate", False, "3-1-1-0"),
        ("Press en máquina convergente de pecho", "chest", ["triceps", "shoulders"], ["guided_machine"], "reps_load", "external_weight", "horizontal_push", "compound", "push", "beginner", False, "3-1-1-0"),
        ("Press inclinado en máquina de palanca", "chest", ["shoulders", "triceps"], ["guided_machine"], "reps_load", "external_weight", "horizontal_push", "compound", "push", "beginner", False, "3-1-1-0"),
        ("Press inclinado en Multipower", "chest", ["shoulders", "triceps"], ["smith_machine", "bench"], "reps_load", "external_weight", "horizontal_push", "compound", "push", "beginner", False, "3-1-1-0"),
        ("Cruces en polea alta para pectoral inferior", "chest", ["shoulders"], ["cable_machine"], "reps_load", "external_weight", "horizontal_push", "isolation", "push", "beginner", False, "2-1-1-1"),
        ("Cruces en polea baja a media para haz clavicular", "chest", ["shoulders"], ["cable_machine"], "reps_load", "external_weight", "horizontal_push", "isolation", "push", "beginner", False, "2-1-1-1"),
        ("Aperturas en máquina Pec Deck", "chest", ["shoulders"], ["guided_machine"], "reps_load", "external_weight", "horizontal_push", "isolation", "push", "beginner", False, "3-1-1-1"),
        ("Fondos en paralelas para pectoral", "chest", ["triceps", "shoulders"], ["bodyweight_floor"], "reps_load", "bodyweight", "horizontal_push", "compound", "push", "intermediate", False, "3-1-1-0"),
        # Espalda y trapecio
        ("Dominadas pronas", "back_lats", ["biceps", "upper_back_traps", "core"], ["pullup_bar"], "reps_load", "bodyweight", "vertical_pull", "compound", "pull", "intermediate", False, "2-0-1-1"),
        ("Dominadas supinas (Chin-ups)", "back_lats", ["biceps", "core"], ["pullup_bar"], "reps_load", "bodyweight", "vertical_pull", "compound", "pull", "intermediate", False, "2-0-1-1"),
        ("Dominadas asistidas en máquina", "back_lats", ["biceps", "core"], ["assisted_machine"], "reps_load", "assisted", "vertical_pull", "compound", "pull", "beginner", False, "2-0-1-1"),
        ("Jalón al pecho agarre neutro cerrado", "back_lats", ["biceps", "upper_back_traps"], ["cable_machine"], "reps_load", "external_weight", "vertical_pull", "compound", "pull", "beginner", False, "2-1-1-1"),
        ("Jalón unilateral en polea alta", "back_lats", ["biceps", "forearms"], ["cable_machine"], "reps_load", "external_weight", "vertical_pull", "compound", "pull", "intermediate", True, "2-1-1-1"),
        ("Remo con barra inclinado (Bent-over Row)", "back_lats", ["upper_back_traps", "biceps", "lower_back"], ["barbell"], "reps_load", "external_weight", "horizontal_pull", "compound", "pull", "intermediate", False, "2-1-1-0"),
        ("Remo Pendlay con barra desde el suelo", "back_lats", ["upper_back_traps", "lower_back", "biceps"], ["barbell"], "reps_load", "external_weight", "horizontal_pull", "compound", "pull", "advanced", False, "1-1-X-0"),
        ("Remo en máquina con apoyo pectoral (T-Bar / Chest Supported)", "upper_back_traps", ["back_lats", "biceps", "shoulders"], ["guided_machine"], "reps_load", "external_weight", "horizontal_pull", "compound", "pull", "beginner", False, "2-1-1-1"),
        ("Remo Gironda en polea baja", "back_lats", ["upper_back_traps", "biceps"], ["cable_machine"], "reps_load", "external_weight", "horizontal_pull", "compound", "pull", "beginner", False, "2-1-1-1"),
        ("Remo unilateral con mancuerna a un brazo", "back_lats", ["upper_back_traps", "biceps", "core"], ["dumbbell", "bench"], "reps_load", "external_weight", "horizontal_pull", "compound", "pull", "intermediate", True, "2-1-1-1"),
        ("Pullover en polea alta con cuerda", "back_lats", ["triceps", "core"], ["cable_machine"], "reps_load", "external_weight", "vertical_pull", "isolation", "pull", "beginner", False, "2-1-1-1"),
        ("Face Pull en polea alta", "upper_back_traps", ["shoulders"], ["cable_machine"], "reps_load", "external_weight", "horizontal_pull", "isolation", "pull", "beginner", False, "2-1-1-1"),
        ("Encogimientos de trapecio con barra", "upper_back_traps", ["forearms"], ["barbell"], "reps_load", "external_weight", "horizontal_pull", "isolation", "pull", "beginner", False, "2-1-1-1"),
        # Hombros
        ("Press militar de pie con barra", "shoulders", ["triceps", "core"], ["barbell"], "reps_load", "external_weight", "vertical_push", "compound", "push", "intermediate", False, "2-1-1-0"),
        ("Press de hombro sentado con mancuernas", "shoulders", ["triceps"], ["dumbbell", "bench"], "reps_load", "external_weight", "vertical_push", "compound", "push", "beginner", False, "3-1-1-0"),
        ("Press de hombro en máquina guiada", "shoulders", ["triceps"], ["guided_machine"], "reps_load", "external_weight", "vertical_push", "compound", "push", "beginner", False, "3-1-1-0"),
        ("Elevaciones laterales con mancuernas", "shoulders", ["upper_back_traps"], ["dumbbell"], "reps_load", "external_weight", "isolation_arm", "isolation", "push", "beginner", False, "2-1-1-1"),
        ("Elevaciones laterales en polea baja unilateral", "shoulders", ["upper_back_traps"], ["cable_machine"], "reps_load", "external_weight", "isolation_arm", "isolation", "push", "intermediate", True, "2-1-1-1"),
        ("Pájaros en máquina inversa (Reverse Pec Deck)", "shoulders", ["upper_back_traps"], ["guided_machine"], "reps_load", "external_weight", "horizontal_pull", "isolation", "pull", "beginner", False, "2-1-1-1"),
        ("Pájaros inclinados con mancuernas", "shoulders", ["upper_back_traps"], ["dumbbell", "bench"], "reps_load", "external_weight", "horizontal_pull", "isolation", "pull", "intermediate", False, "2-1-1-1"),
        # Bíceps y Tríceps
        ("Curl de bíceps con barra Z", "biceps", ["forearms"], ["ez_bar"], "reps_load", "external_weight", "isolation_arm", "isolation", "pull", "beginner", False, "2-1-1-1"),
        ("Curl inclinado con mancuernas en banco", "biceps", ["forearms"], ["dumbbell", "bench"], "reps_load", "external_weight", "isolation_arm", "isolation", "pull", "intermediate", False, "3-1-1-0"),
        ("Curl martillo con mancuernas", "biceps", ["forearms"], ["dumbbell"], "reps_load", "external_weight", "isolation_arm", "isolation", "pull", "beginner", False, "2-1-1-0"),
        ("Curl Bayesiano unilateral en polea baja", "biceps", ["forearms"], ["cable_machine"], "reps_load", "external_weight", "isolation_arm", "isolation", "pull", "intermediate", True, "3-1-1-0"),
        ("Curl predicador en máquina o banco Scott", "biceps", ["forearms"], ["guided_machine"], "reps_load", "external_weight", "isolation_arm", "isolation", "pull", "beginner", False, "3-1-1-0"),
        ("Extensión en polea bilateral", "triceps", [], ["cable_machine"], "reps_load", "external_weight", "isolation_arm", "isolation", "push", "beginner", False, "2-1-1-1"),
        ("Extensión en polea unilateral", "triceps", [], ["cable_machine"], "reps_load", "external_weight", "isolation_arm", "isolation", "push", "intermediate", True, "2-1-1-1"),
        ("Extensión unilateral en polea a 90°", "triceps", [], ["cable_machine"], "reps_load", "external_weight", "isolation_arm", "isolation", "push", "intermediate", True, "3-1-1-0"),
        ("Extensión de tríceps sobre la cabeza en polea con cuerda", "triceps", [], ["cable_machine"], "reps_load", "external_weight", "isolation_arm", "isolation", "push", "beginner", False, "3-1-1-0"),
        ("Press francés con barra Z en banco plano", "triceps", [], ["ez_bar", "bench"], "reps_load", "external_weight", "isolation_arm", "isolation", "push", "intermediate", False, "3-1-1-0"),
        ("Press de banca con agarre estrecho", "triceps", ["chest", "shoulders"], ["barbell", "bench"], "reps_load", "external_weight", "horizontal_push", "compound", "push", "intermediate", False, "2-1-1-0"),
        # Cuádriceps, Isquiosurales, Glúteos y Pantorrillas
        ("Sentadilla trasera con barra", "quadriceps", ["glutes", "core", "hamstrings"], ["barbell"], "reps_load", "external_weight", "squat", "compound", "push", "intermediate", False, "3-0-1-0"),
        ("Sentadilla frontal con barra", "quadriceps", ["glutes", "core", "upper_back_traps"], ["barbell"], "reps_load", "external_weight", "squat", "compound", "push", "advanced", False, "3-1-1-0"),
        ("Sentadilla Hack en máquina", "quadriceps", ["glutes"], ["guided_machine"], "reps_load", "external_weight", "squat", "compound", "push", "beginner", False, "3-1-1-0"),
        ("Sentadilla Péndulo (Pendulum Squat)", "quadriceps", ["glutes"], ["guided_machine"], "reps_load", "external_weight", "squat", "compound", "push", "intermediate", False, "3-1-1-0"),
        ("Prensa de piernas inclinada 45°", "quadriceps", ["glutes", "hamstrings"], ["guided_machine"], "reps_load", "external_weight", "squat", "compound", "push", "beginner", False, "3-1-1-0"),
        ("Zancada búlgara con mancuernas", "quadriceps", ["glutes", "core"], ["dumbbell", "bench"], "reps_load", "external_weight", "lunge_unilateral", "compound", "push", "intermediate", True, "2-1-1-0"),
        ("Zancada en Multipower", "quadriceps", ["glutes"], ["smith_machine"], "reps_load", "external_weight", "lunge_unilateral", "compound", "push", "intermediate", True, "2-1-1-0"),
        ("Extensión de cuádriceps en máquina", "quadriceps", [], ["guided_machine"], "reps_load", "external_weight", "isolation_leg", "isolation", "push", "beginner", False, "2-1-1-1"),
        ("Peso muerto convencional con barra", "hamstrings", ["glutes", "lower_back", "upper_back_traps", "forearms"], ["barbell"], "reps_load", "external_weight", "hinge", "compound", "pull", "intermediate", False, "2-1-1-0"),
        ("Peso muerto rumano con barra", "hamstrings", ["glutes", "lower_back"], ["barbell"], "reps_load", "external_weight", "hinge", "compound", "pull", "intermediate", False, "3-1-1-0"),
        ("Peso muerto rumano con mancuernas", "hamstrings", ["glutes", "lower_back"], ["dumbbell"], "reps_load", "external_weight", "hinge", "compound", "pull", "beginner", False, "3-1-1-0"),
        ("Peso muerto con barra hexagonal (Trap Bar)", "quadriceps", ["glutes", "hamstrings", "lower_back"], ["trap_bar"], "reps_load", "external_weight", "hinge", "compound", "pull", "intermediate", False, "2-1-1-0"),
        ("Curl femoral sentado en máquina", "hamstrings", [], ["guided_machine"], "reps_load", "external_weight", "isolation_leg", "isolation", "pull", "beginner", False, "3-1-1-1"),
        ("Curl femoral tumbado en máquina", "hamstrings", ["calves"], ["guided_machine"], "reps_load", "external_weight", "isolation_leg", "isolation", "pull", "beginner", False, "3-1-1-0"),
        ("Hip Thrust con barra", "glutes", ["hamstrings", "quadriceps"], ["barbell", "bench"], "reps_load", "external_weight", "hinge", "compound", "push", "intermediate", False, "2-1-1-1"),
        ("Hip Thrust en máquina", "glutes", ["hamstrings"], ["guided_machine"], "reps_load", "external_weight", "hinge", "compound", "push", "beginner", False, "2-1-1-1"),
        ("Abducción de cadera en máquina", "abductors", ["glutes"], ["guided_machine"], "reps_load", "external_weight", "isolation_leg", "isolation", "push", "beginner", False, "2-1-1-1"),
        ("Aducción de cadera en máquina", "adductors", [], ["guided_machine"], "reps_load", "external_weight", "isolation_leg", "isolation", "pull", "beginner", False, "2-1-1-1"),
        ("Elevación de talones de pie en máquina o Multipower", "calves", [], ["guided_machine"], "reps_load", "external_weight", "isolation_leg", "isolation", "push", "beginner", False, "2-2-1-1"),
        ("Elevación de talones sentado (sóleo)", "calves", [], ["guided_machine"], "reps_load", "external_weight", "isolation_leg", "isolation", "push", "beginner", False, "2-2-1-1"),
        # Core, Acarreo y Cardio
        ("Plancha abdominal frontal", "core", ["shoulders", "glutes"], ["bodyweight_floor"], "duration", "none", "core_stability", "isometric", "static", "beginner", False, "Isométrico"),
        ("Plancha lateral isométrica", "core", ["abductors"], ["bodyweight_floor"], "duration", "none", "core_stability", "isometric", "static", "beginner", True, "Isométrico"),
        ("Press Pallof en polea (anti-rotación)", "core", ["shoulders", "glutes"], ["cable_machine"], "reps_load", "external_weight", "core_stability", "isometric", "static", "beginner", True, "2-2-1-0"),
        ("Crunch abdominal en polea alta de rodillas", "core", [], ["cable_machine"], "reps_load", "external_weight", "core_flexion", "isolation", "pull", "beginner", False, "2-1-1-1"),
        ("Elevaciones de piernas colgado en barra", "core", ["forearms"], ["pullup_bar"], "reps_only", "bodyweight", "core_flexion", "compound", "pull", "intermediate", False, "2-1-1-0"),
        ("Rueda abdominal (Ab Wheel Rollout)", "core", ["shoulders", "back_lats"], ["bodyweight_floor"], "reps_only", "bodyweight", "core_stability", "compound", "static", "intermediate", False, "3-1-1-0"),
        ("Paseo del granjero con mancuernas o Trap Bar", "full_body", ["forearms", "upper_back_traps", "core"], ["dumbbell"], "distance_duration", "none", "carry", "compound", "dynamic", "beginner", False, "Continuo"),
        ("Remo en ergómetro", "full_body", ["back_lats", "quadriceps"], ["erg_rower"], "distance_duration", "none", "locomotion_cardio", "dynamic_cardio", "dynamic", "beginner", False, "Continuo"),
        ("Carrera continua / Cinta de correr", "full_body", ["quadriceps", "hamstrings", "calves"], ["erg_rower"], "distance_duration", "none", "locomotion_cardio", "dynamic_cardio", "dynamic", "beginner", False, "Continuo"),
    ]

    entries = []
    for (
        name, primary, secs, eqs, track, load, pattern, mech, force, diff, uni, tempo
    ) in specs:
        entries.append(
            {
                "name": name,
                "primary_muscle": primary,
                "secondary_muscles": [{"code": s, "involvement": "medium"} for s in secs],
                "equipment": eqs,
                "tracking_type": track,
                "load_type": load,
                "movement_pattern": pattern,
                "mechanic_type": mech,
                "force_type": force,
                "difficulty_level": diff,
                "is_unilateral": uni,
                "recommended_tempo": tempo,
                "description": f"Ejercicio de entrenamiento estructurado para {name.lower()}.",
                "instructions": "Ejecutar manteniendo control excéntrico, recorrido completo y técnica estricta.",
                "video_url": _video_search_url(name),
            }
        )
    return entries


def _fetch_free_exercise_db():
    raw = json.loads(urllib.request.urlopen(FREE_EX_DB_URL, timeout=20).read().decode("utf-8"))
    results = []
    for item in raw:
        en_name = (item.get("name") or "").strip()
        if not en_name:
            continue
        es_name = _translate_title(en_name)
        prim_list = item.get("primaryMuscles") or []
        primary = MUSCLE_MAP.get(prim_list[0].lower(), "full_body") if prim_list else "full_body"
        secondary = []
        for m in (item.get("secondaryMuscles") or []) + prim_list[1:]:
            code = MUSCLE_MAP.get(m.lower())
            if code and code != primary and all(x["code"] != code for x in secondary):
                secondary.append({"code": code, "involvement": "medium"})

        eq_raw = (item.get("equipment") or "none").lower()
        eq_code = EQUIP_MAP.get(eq_raw, "bodyweight_floor")
        force = FORCE_MAP.get((item.get("force") or "").lower(), "dynamic")
        mech = MECH_MAP.get((item.get("mechanic") or "").lower(), "compound")
        diff = LEVEL_MAP.get((item.get("level") or "").lower(), "intermediate")
        cat = (item.get("category") or "strength").lower()

        pattern = _infer_pattern(en_name, primary, cat, force)
        tracking_type, load_type = _infer_tracking_and_load(en_name, eq_code, cat, force)
        if cat == "cardio":
            mech = "dynamic_cardio"
            force = "dynamic"
        elif force == "static" or tracking_type == "duration":
            mech = "isometric"

        instructions = "\n".join(item.get("instructions") or [])
        results.append(
            {
                "name": es_name,
                "primary_muscle": primary,
                "secondary_muscles": secondary,
                "equipment": [eq_code],
                "tracking_type": tracking_type,
                "load_type": load_type,
                "movement_pattern": pattern,
                "mechanic_type": mech,
                "force_type": force,
                "difficulty_level": diff,
                "is_unilateral": _infer_unilateral(en_name),
                "recommended_tempo": "Isométrico" if tracking_type == "duration" else "",
                "description": f"Referencia: {en_name} ({cat}).",
                "instructions": instructions[:2000],
                "video_url": _video_search_url(en_name),
            }
        )
    return results


def _fetch_wger_exercises():
    results = []
    next_url = WGER_BASE_URL
    page = 0
    while next_url and page < 12:
        page += 1
        try:
            payload = json.loads(urllib.request.urlopen(next_url, timeout=12).read().decode("utf-8"))
        except Exception as exc:
            print(f"[warn] Wger page {page} skipped: {exc}")
            break
        for row in payload.get("results") or []:
            translations = row.get("translations") or []
            es_trans = next((t for t in translations if t.get("language") == 4 and t.get("name")), None)
            en_trans = next((t for t in translations if t.get("language") == 2 and t.get("name")), None)
            chosen = es_trans or en_trans
            if not chosen:
                continue
            raw_name = (chosen.get("name") or "").strip()
            if not raw_name:
                continue
            clean_name = raw_name[:150] if es_trans else _translate_title(raw_name)

            muscles = row.get("muscles") or []
            primary = "full_body"
            for m in muscles:
                mapped = WGER_MUSCLE_MAP.get(m.get("name"))
                if mapped:
                    primary = mapped
                    break

            secondary = []
            for m in row.get("muscles_secondary") or []:
                mapped = WGER_MUSCLE_MAP.get(m.get("name"))
                if mapped and mapped != primary and all(x["code"] != mapped for x in secondary):
                    secondary.append({"code": mapped, "involvement": "medium"})

            eq_list = []
            for eq in row.get("equipment") or []:
                mapped_eq = WGER_EQUIP_MAP.get(eq.get("name"), "bodyweight_floor")
                if mapped_eq not in eq_list:
                    eq_list.append(mapped_eq)
            if not eq_list:
                eq_list = ["bodyweight_floor"]

            videos = row.get("videos") or []
            video_url = ""
            for v in videos:
                cand = (v.get("video") or "").strip()
                if cand and len(cand) <= 200:
                    video_url = cand
                    break
            if not video_url:
                video_url = _video_search_url(raw_name)

            cat_name = ((row.get("category") or {}).get("name") or "").lower()
            is_cardio = "cardio" in cat_name
            tracking_type, load_type = _infer_tracking_and_load(
                raw_name,
                eq_list[0],
                "cardio" if is_cardio else "strength",
                "dynamic",
            )
            desc = _strip_html(chosen.get("description") or "")
            results.append(
                {
                    "name": clean_name,
                    "primary_muscle": primary,
                    "secondary_muscles": secondary,
                    "equipment": eq_list,
                    "tracking_type": tracking_type,
                    "load_type": load_type,
                    "movement_pattern": _infer_pattern(raw_name, primary, "cardio" if is_cardio else "strength", "dynamic"),
                    "mechanic_type": "dynamic_cardio" if is_cardio else "compound",
                    "force_type": "dynamic",
                    "difficulty_level": "intermediate",
                    "is_unilateral": _infer_unilateral(raw_name),
                    "description": desc[:1000] if desc else f"Ejercicio importado ({cat_name or 'general'}).",
                    "instructions": desc[:2000],
                    "video_url": video_url,
                }
            )
        next_url = payload.get("next")
    return results


def build():
    curated = _curated_spanish_exercises()
    free_db = _fetch_free_exercise_db()
    wger_db = _fetch_wger_exercises()

    merged = {}
    for source_list in (curated, wger_db, free_db):
        for item in source_list:
            key = item["name"].strip().lower()
            if not key:
                continue
            if key not in merged:
                merged[key] = item
            else:
                # Si ya existía sin video directo (solo search URL) y wger aporta video directo .mp4/.mov, enriquecemos video_url
                cur_vid = merged[key].get("video_url", "")
                new_vid = item.get("video_url", "")
                if "youtube.com/results" in cur_vid and new_vid and "wger.de/media" in new_vid:
                    merged[key]["video_url"] = new_vid

    ordered = sorted(merged.values(), key=lambda x: x["name"].lower())
    OUTPUT_PATH.write_text(json.dumps(ordered, ensure_ascii=False, indent=2), encoding="utf-8")
    direct_videos = sum(1 for x in ordered if "wger.de/media" in x.get("video_url", ""))
    print(f"Generated {len(ordered)} unique exercises in {OUTPUT_PATH} ({direct_videos} direct MP4/MOV + rest technique video links)")


if __name__ == "__main__":
    build()
