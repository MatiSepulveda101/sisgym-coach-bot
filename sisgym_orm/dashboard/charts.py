"""Formato común de gráficos; sin consultas ni decisiones de autorización."""

from datetime import datetime, time, timedelta, timezone as dt_timezone

from django.utils import timezone


def series(label, points, *, daily=False):
    result = []
    previous_day = None
    axis_timezone = "UTC"
    for when, value in sorted(points, key=lambda point: point[0]):
        if isinstance(when, datetime):
            axis_timezone = timezone.get_current_timezone_name()
            local = timezone.localtime(when) if timezone.is_aware(when) else when
            day = local.date()
            label_date = local.strftime("%d/%m/%Y %H:%M")
            stamp = when.timestamp() * 1000
        else:
            day = when
            label_date = day.strftime("%d/%m/%Y")
            stamp = datetime.combine(day, time(), dt_timezone.utc).timestamp() * 1000
        if daily and previous_day and day - previous_day > timedelta(days=1):
            gap = previous_day + timedelta(days=1)
            result.append({"x": datetime.combine(gap, time(), dt_timezone.utc).timestamp() * 1000,
                           "y": None, "date": gap.isoformat(), "label": gap.strftime("%d/%m/%Y"), "gap": True})
        result.append({"x": stamp, "y": float(value) if value is not None else None,
                       "date": day.isoformat(), "label": label_date})
        previous_day = day
    return {"label": label, "data": result, "time_zone": axis_timezone}


def chart(key, title, unit, datasets, *, description="", kind="line", minimum=None, maximum=None):
    rows = {}
    for index, dataset in enumerate(datasets):
        for point in dataset["data"]:
            if point.get("gap"):
                continue
            row = rows.setdefault(point["x"], {"timestamp": point["x"], "date": point["date"],
                                               "label": point["label"], "values": [None] * len(datasets)})
            row["values"][index] = point["y"]
    return {"key": key, "title": title, "unit": unit, "datasets": datasets,
            "time_zone": datasets[0]["time_zone"] if datasets else "UTC",
            "description": description, "kind": kind, "minimum": minimum, "maximum": maximum,
            "rows": sorted(rows.values(), key=lambda row: row["timestamp"], reverse=True),
            "has_data": any(p["y"] is not None for ds in datasets for p in ds["data"])}


def bundle(charts, reference_date=None):
    return {"charts": charts, "reference_date": (reference_date or timezone.localdate()).isoformat()}


def average(values):
    known = [value for value in values if value is not None]
    return sum(known) / len(known) if known else None


def known_sum(values):
    known = [value for value in values if value is not None]
    return sum(known) if known else None
