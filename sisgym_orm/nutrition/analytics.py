from dashboard.charts import bundle, chart, series


def build_nutrition_charts(logs, goals, reference_date=None):
    from .services import resolve_goal_for_date

    ordered = sorted(logs, key=lambda log: log.date)
    matched = {log.date: resolve_goal_for_date(goals, log.date) for log in ordered}

    def actual(field, label):
        return series(label, [(log.date, getattr(log, field)) for log in ordered], daily=True)

    def target(field, label="Objetivo vigente"):
        return series(label, [(log.date, getattr(matched[log.date], field) if matched[log.date] else None)
                              for log in ordered], daily=True)

    charts = [chart("calories", "Calorías registradas y objetivo", "kcal", [
        actual("calories_kcal", "Registradas"), target("effective_calories_kcal"),
        actual("atwater_estimate_kcal", "Estimación 4P + 4C + 9G"),
    ], description="La estimación Atwater se muestra por separado. El objetivo corresponde a la vigencia de cada fecha.", minimum=0)]
    for key, field, title in [("protein", "protein_g", "Proteínas"),
                               ("carbs", "carbohydrate_g", "Carbohidratos"), ("fat", "fat_g", "Grasas")]:
        charts.append(chart(key, title + " y objetivo", "g", [actual(field, title), target(field)], minimum=0))
    charts.append(chart("water", "Agua registrada", "ml", [actual("water_ml", "Agua")], minimum=0, kind="bar"))
    gaps = []
    for log in ordered:
        goal = matched[log.date]
        value = log.calories_kcal - goal.effective_calories_kcal if goal and log.calories_kcal is not None else None
        gaps.append((log.date, value))
    charts.append(chart("calorie-gap", "Diferencia respecto al objetivo calórico", "kcal",
                        [series("Registradas − objetivo", gaps, daily=True)], kind="bar",
                        description="Positivo: sobre el objetivo; negativo: por debajo. No representa gasto ni balance energético."))
    charts.append(chart("macro-energy", "Energía estimada por macronutriente", "kcal", [
        series(label, [(log.date, getattr(log, field) * factor if getattr(log, field) is not None else None)
                       for log in ordered], daily=True)
        for field, label, factor in [("protein_g", "Proteínas × 4", 4),
                                     ("carbohydrate_g", "Carbohidratos × 4", 4), ("fat_g", "Grasas × 9", 9)]
    ], minimum=0, kind="bar", description="Aportes estimados con Atwater, sin sumar calorías ingresadas a las de comidas."))
    return bundle(charts, reference_date)
