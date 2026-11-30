from dashboard.charts import bundle, chart, series


def build_wellness_charts(checkins, discomforts, reference_date=None):
    charts = []
    for key, field, title, unit, minimum, maximum in [
        ("sleep", "sleep_hours", "Horas de sueño", "h", 0, 24),
        ("sleep-quality", "sleep_quality", "Calidad del sueño", "1–5", 1, 5),
        ("energy", "energy_level", "Energía diaria", "1–5", 1, 5),
        ("stress", "stress_level", "Estrés diario", "1–5", 1, 5),
        ("motivation", "motivation_level", "Motivación para entrenar", "1–5", 1, 5),
    ]:
        charts.append(chart(key, title, unit, [series(title, [(c.date, getattr(c, field)) for c in checkins], daily=True)],
                            minimum=minimum, maximum=maximum,
                            description="Mayor valor indica más estrés." if field == "stress_level" else ""))
    groups = {}
    for report in discomforts:
        label = f"{report.get_body_area_display()} · {report.get_side_display()}"
        groups.setdefault(label, []).append((report.reported_at, report.intensity))
    charts.append(chart("discomfort", "Intensidad de molestias por zona y lado", "0–10",
                        [series(label, points) for label, points in sorted(groups.items())], minimum=0, maximum=10,
                        description="Cada punto es un reporte. Ausencia de reporte no equivale a ausencia de molestia."))
    return bundle(charts, reference_date)
