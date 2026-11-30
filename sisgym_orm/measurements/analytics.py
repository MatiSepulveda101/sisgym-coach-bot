from dashboard.charts import bundle, chart, series


def build_measurement_charts(site_evolution):
    charts = []
    for index, row in enumerate(site_evolution):
        charts.append(chart(f"measurement-{index}", f"{row['measurement_type'].name} · {row['side_label']}",
                            row["unit"], [series("Valor representativo", [
                                (point["measured_at"], point["value"]) for point in row["history_points"]])],
                            description=f"Protocolo: {row['protocol']}. Lectura directa, media de 2 tomas o mediana de 3+ tomas."))
    return bundle(charts)
