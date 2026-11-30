from coaching.models import DataAccessGrant
from coaching.services import has_athlete_access

from .charts import bundle


def build_progress_summary(viewer, athlete_profile):
    """Consulta únicamente categorías autorizadas, incluso al invocarse fuera del panel."""
    from measurements.services import build_athlete_measurements_overview
    from nutrition.analytics import build_nutrition_charts
    from nutrition.models import DailyNutritionLog, NutritionGoal
    from wellness.analytics import build_wellness_charts
    from wellness.models import DailyCheckIn
    from workouts.analytics import build_workout_charts

    charts = []
    if has_athlete_access(viewer, athlete_profile, DataAccessGrant.Category.NUTRITION):
        data = build_nutrition_charts(DailyNutritionLog.objects.filter(athlete=athlete_profile),
                                     list(NutritionGoal.objects.filter(athlete=athlete_profile)))
        charts.extend(c for c in data["charts"] if c["key"] in {"calories", "water"})
    if has_athlete_access(viewer, athlete_profile, DataAccessGrant.Category.WELLNESS):
        data = build_wellness_charts(DailyCheckIn.objects.filter(athlete=athlete_profile), [])
        charts.extend(c for c in data["charts"] if c["key"] in {"sleep", "energy", "stress"})
    if has_athlete_access(viewer, athlete_profile, DataAccessGrant.Category.TRAINING):
        data = build_workout_charts(athlete_profile)
        charts.extend(c for c in data["charts"] if c["key"] in {"workout-volume", "workout-frequency", "workout-rpe"})
    if has_athlete_access(viewer, athlete_profile, DataAccessGrant.Category.MEASUREMENTS):
        data = build_athlete_measurements_overview(athlete_profile)
        charts.extend(data["measurement_charts"]["charts"][:2])
    return bundle(charts)
