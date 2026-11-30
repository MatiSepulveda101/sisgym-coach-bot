from collections import defaultdict
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from pathlib import Path
import struct
import uuid

from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import transaction
from django.utils import timezone

from coaching.models import DataAccessGrant
from coaching.services import require_athlete_access

from .models import (
    BodyAssessment,
    MeasurementReading,
    MeasurementSide,
    MeasurementSource,
    MeasurementType,
    PhotoView,
    ProgressPhoto,
)

INITIAL_MEASUREMENT_TYPES = [
    (
        "weight",
        "Peso corporal",
        "weight",
        "kg",
        False,
        10,
        "En ayunas, sin calzado ni ropa pesada.",
    ),
    (
        "height",
        "Estatura",
        "height",
        "cm",
        False,
        20,
        "Plano de Frankfort, inspiración profunda en tallímetro.",
    ),
    (
        "waist_circumference",
        "Circunferencia de cintura",
        "circumference",
        "cm",
        False,
        30,
        "Punto más estrecho entre borde costal inferior y cresta ilíaca.",
    ),
    (
        "hip_circumference",
        "Circunferencia de cadera",
        "circumference",
        "cm",
        False,
        40,
        "Nivel de máxima prominencia glútea posterior.",
    ),
    (
        "chest_circumference",
        "Circunferencia de pecho",
        "circumference",
        "cm",
        False,
        50,
        "Nivel mesoesternal al final de espiración normal.",
    ),
    (
        "arm_circumference",
        "Circunferencia de brazo",
        "circumference",
        "cm",
        True,
        60,
        "Punto acromiale-radiale medio (especificar lado y condición en notas).",
    ),
    (
        "thigh_circumference",
        "Circunferencia de muslo",
        "circumference",
        "cm",
        True,
        70,
        "Nivel medio trochanterion-tibiale laterale (especificar lado).",
    ),
    (
        "calf_circumference",
        "Circunferencia de pantorrilla",
        "circumference",
        "cm",
        True,
        80,
        "Perímetro máximo de pierna (especificar lado).",
    ),
    (
        "triceps_skinfold",
        "Pliegue tricipital",
        "skinfold",
        "mm",
        True,
        90,
        "Pliegue vertical en cara posterior línea acromiale-radiale media.",
    ),
    (
        "subscapular_skinfold",
        "Pliegue subescapular",
        "skinfold",
        "mm",
        True,
        100,
        "Pliegue oblicuo a 45° bajo el ángulo inferior de la escápula.",
    ),
    (
        "abdominal_skinfold",
        "Pliegue abdominal",
        "skinfold",
        "mm",
        True,
        110,
        "Pliegue vertical a 5 cm lateral del punto onfálico.",
    ),
]


def seed_initial_measurement_types(apps_or_none=None):
    """Pobla el catálogo antropométrico inicial de manera idempotente."""
    model = (
        apps_or_none.get_model("measurements", "MeasurementType")
        if apps_or_none is not None
        else MeasurementType
    )
    for code, name, category, canonical_unit, supports_side, display_order, protocol_hint in INITIAL_MEASUREMENT_TYPES:
        model.objects.update_or_create(
            code=code,
            defaults={
                "name": name,
                "category": category,
                "canonical_unit": canonical_unit,
                "supports_side": supports_side,
                "display_order": display_order,
                "protocol_hint": protocol_hint,
                "is_active": True,
            },
        )


def _parse_positive_decimal(raw_value):
    if raw_value is None or str(raw_value).strip() == "":
        raise ValidationError("El valor de la medición es obligatorio.")
    try:
        dec = raw_value if isinstance(raw_value, Decimal) else Decimal(str(raw_value).strip().replace(",", "."))
    except (InvalidOperation, ValueError):
        raise ValidationError("Ingresa un valor numérico válido para la medición.")
    if not dec.is_finite() or dec <= 0:
        raise ValidationError("El valor de la medición debe ser mayor a cero.")
    return dec.quantize(Decimal("0.001"), rounding=ROUND_HALF_UP)


def validate_reading_input(*, measurement_type, value, unit=None, side=None):
    """Valida positividad, unidad canónica explícita y lateralidad respecto al catálogo."""
    if not measurement_type.is_active:
        raise ValidationError(f"El tipo de medición «{measurement_type.name}» no está activo.")

    normalized_value = _parse_positive_decimal(value)
    resolved_unit = (unit or measurement_type.canonical_unit).strip()
    if resolved_unit != measurement_type.canonical_unit:
        raise ValidationError(
            f"Unidad incompatible para «{measurement_type.name}»: la unidad canónica es {measurement_type.canonical_unit} "
            f"(no se realizan conversiones automáticas sin registro expreso)."
        )

    resolved_side = (side or MeasurementSide.NOT_APPLICABLE).strip()
    if resolved_side not in MeasurementSide.values:
        raise ValidationError("Lateralidad no válida.")
    if not measurement_type.supports_side and resolved_side != MeasurementSide.NOT_APPLICABLE:
        raise ValidationError(
            f"«{measurement_type.name}» no admite lateralidad; selecciona «No aplica»."
        )

    return normalized_value, resolved_unit, resolved_side


def create_body_assessment(
    *,
    actor,
    athlete_profile,
    measured_at=None,
    instrument="",
    protocol="",
    conditions="",
    notes="",
    readings_data=None,
    source=None,
):
    """Crea una evaluación corporal y sus lecturas iniciales dentro de una transacción verificada."""
    with transaction.atomic():
        require_athlete_access(
            actor,
            athlete_profile,
            DataAccessGrant.Category.MEASUREMENTS,
            require_edit=True,
            lock=True,
        )
        if source in MeasurementSource.values:
            resolved_source = source
        elif actor.pk == athlete_profile.pk:
            resolved_source = MeasurementSource.ATHLETE_MANUAL
        else:
            resolved_source = MeasurementSource.COACH_MANUAL

        assessment = BodyAssessment.objects.create(
            athlete=athlete_profile,
            measured_at=measured_at or timezone.now(),
            recorded_by=actor,
            source=resolved_source,
            instrument=(instrument or "").strip()[:150],
            protocol=(protocol or "").strip()[:100],
            conditions=(conditions or "").strip()[:200],
            notes=(notes or "").strip(),
        )

        rep_counters = defaultdict(int)
        for row in readings_data or []:
            mtype = row["measurement_type"]
            norm_val, resolved_unit, resolved_side = validate_reading_input(
                measurement_type=mtype,
                value=row["value"],
                unit=row.get("unit"),
                side=row.get("side"),
            )
            explicit_rep = row.get("repetition_index")
            if explicit_rep is not None:
                if int(explicit_rep) < 1:
                    raise ValidationError("El número de lectura debe ser mayor o igual a 1.")
                rep_idx = int(explicit_rep)
                if rep_counters[(mtype.pk, resolved_side)] < rep_idx:
                    rep_counters[(mtype.pk, resolved_side)] = rep_idx
            else:
                rep_counters[(mtype.pk, resolved_side)] += 1
                rep_idx = rep_counters[(mtype.pk, resolved_side)]

            MeasurementReading.objects.create(
                assessment=assessment,
                measurement_type=mtype,
                value=norm_val,
                unit=resolved_unit,
                side=resolved_side,
                repetition_index=rep_idx,
                notes=(row.get("notes") or "").strip()[:255],
            )
        return assessment


def add_measurement_reading(
    *,
    actor,
    assessment,
    measurement_type,
    value,
    unit=None,
    side=None,
    repetition_index=None,
    notes="",
):
    """Agrega una nueva lectura (o toma repetida) conservando intactas las lecturas previas."""
    with transaction.atomic():
        locked_assessment = (
            BodyAssessment.objects.select_for_update()
            .select_related("athlete__user")
            .get(pk=assessment.pk)
        )
        require_athlete_access(
            actor,
            locked_assessment.athlete,
            DataAccessGrant.Category.MEASUREMENTS,
            require_edit=True,
            lock=True,
        )
        norm_val, resolved_unit, resolved_side = validate_reading_input(
            measurement_type=measurement_type,
            value=value,
            unit=unit,
            side=side,
        )

        if repetition_index is None:
            last_rep = (
                locked_assessment.readings.filter(
                    measurement_type=measurement_type,
                    side=resolved_side,
                )
                .order_by("-repetition_index")
                .values_list("repetition_index", flat=True)
                .first()
                or 0
            )
            resolved_rep = last_rep + 1
        else:
            resolved_rep = int(repetition_index)
            if resolved_rep < 1:
                raise ValidationError("El número de lectura debe ser mayor o igual a 1.")
            if locked_assessment.readings.filter(
                measurement_type=measurement_type,
                side=resolved_side,
                repetition_index=resolved_rep,
            ).exists():
                raise ValidationError(
                    "Ya existe esa toma (#) para el mismo sitio y lado en esta evaluación; las lecturas originales se conservan intactas."
                )

        return MeasurementReading.objects.create(
            assessment=locked_assessment,
            measurement_type=measurement_type,
            value=norm_val,
            unit=resolved_unit,
            side=resolved_side,
            repetition_index=resolved_rep,
            notes=(notes or "").strip()[:255],
        )


def _compute_mean_and_median(values):
    count = len(values)
    mean_val = (sum(values) / Decimal(count)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    ordered = sorted(values)
    if count % 2 == 1:
        median_raw = ordered[count // 2]
    else:
        median_raw = (ordered[count // 2 - 1] + ordered[count // 2]) / Decimal("2")
    median_val = median_raw.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    if count >= 3:
        rep_val = median_val
        method_label = "Mediana (3+ tomas)"
    elif count == 2:
        rep_val = mean_val
        method_label = "Promedio (2 tomas)"
    else:
        rep_val = values[0]
        method_label = "Lectura directa"
    return mean_val, median_val, rep_val, method_label


def build_assessment_grouped_readings(assessment):
    """Agrupa tomas repetidas por sitio/lado calculando media y mediana sin alterar los valores directos."""
    grouped = {}
    readings = sorted(
        assessment.readings.all(),
        key=lambda r: (r.measurement_type.display_order, r.measurement_type.name, r.side, r.repetition_index),
    )
    for reading in readings:
        key = (reading.measurement_type_id, reading.side)
        if key not in grouped:
            grouped[key] = {
                "measurement_type": reading.measurement_type,
                "side": reading.side,
                "side_label": reading.get_side_display(),
                "unit": reading.unit,
                "readings": [],
            }
        grouped[key]["readings"].append(reading)

    results = []
    for entry in grouped.values():
        vals = [r.value for r in entry["readings"]]
        mean_val, median_val, rep_val, method_label = _compute_mean_and_median(vals)
        results.append(
            {
                **entry,
                "readings_count": len(vals),
                "mean_value": mean_val,
                "median_value": median_val,
                "representative_value": rep_val,
                "method_label": method_label,
            }
        )
    return results


def build_athlete_measurements_overview(athlete_profile):
    """Construye tarjetas de evaluaciones y evolución histórica sin mezclar unidades, lados ni protocolos."""
    from .analytics import build_measurement_charts
    assessments = list(
        BodyAssessment.objects.filter(athlete=athlete_profile)
        .select_related("recorded_by")
        .prefetch_related("readings__measurement_type")
        .order_by("-measured_at", "-created_at")
    )

    assessments_cards = []
    series_map = {}

    for assessment in reversed(assessments):
        groups = build_assessment_grouped_readings(assessment)
        protocol_display = (assessment.protocol or "").strip() or "Sin protocolo especificado"
        protocol_key = (assessment.protocol or "").strip().lower()
        for grp in groups:
            mtype = grp["measurement_type"]
            s_key = (mtype.code, grp["side"], grp["unit"], protocol_key)
            if s_key not in series_map:
                series_map[s_key] = {
                    "measurement_type": mtype,
                    "side": grp["side"],
                    "side_label": grp["side_label"],
                    "unit": grp["unit"],
                    "protocol": protocol_display,
                    "history_points": [],
                }
            series_map[s_key]["history_points"].append(
                {
                    "assessment_id": assessment.pk,
                    "measured_at": assessment.measured_at,
                    "value": grp["representative_value"],
                    "readings_count": grp["readings_count"],
                    "method_label": grp["method_label"],
                }
            )

    for assessment in assessments:
        groups = build_assessment_grouped_readings(assessment)
        assessments_cards.append(
            {
                "assessment": assessment,
                "groups": groups,
                "readings_count": len(assessment.readings.all()),
            }
        )

    site_evolution = []
    for item in series_map.values():
        pts = item["history_points"]
        latest = pts[-1]
        previous = pts[-2] if len(pts) >= 2 else None
        delta = (
            (latest["value"] - previous["value"]).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
            if previous is not None
            else None
        )
        site_evolution.append(
            {
                **item,
                "latest_value": latest["value"],
                "latest_date": latest["measured_at"],
                "previous_value": previous["value"] if previous else None,
                "previous_date": previous["measured_at"] if previous else None,
                "delta": delta,
                "points_count": len(pts),
            }
        )

    site_evolution.sort(
        key=lambda row: (
            row["measurement_type"].display_order,
            row["measurement_type"].name,
            row["side"],
            row["protocol"],
        )
    )

    def _latest_for_code(code):
        matches = [row for row in site_evolution if row["measurement_type"].code == code]
        if not matches:
            return None
        return max(matches, key=lambda r: r["latest_date"])

    latest_weight = _latest_for_code("weight")
    weight_chart = None
    if latest_weight and latest_weight["points_count"] >= 2:
        weight_chart = build_svg_trend_chart(
            [(pt["measured_at"].strftime("%d/%m"), pt["value"]) for pt in latest_weight["history_points"]],
            unit=latest_weight["unit"],
        )

    return {
        "assessments_cards": assessments_cards,
        "site_evolution": site_evolution,
        "measurement_charts": build_measurement_charts(site_evolution),
        "latest_weight": latest_weight,
        "weight_chart": weight_chart,
        "latest_waist": _latest_for_code("waist_circumference"),
        "total_assessments": len(assessments),
        "latest_assessment": assessments[0] if assessments else None,
    }


def build_svg_trend_chart(points, *, unit="", width=520, height=130):
    """Genera coordenadas normalizadas para un gráfico SVG limpio cuando hay >= 2 puntos."""
    if not points or len(points) < 2:
        return None
    pad_x = 18
    pad_y = 18
    inner_w = max(1, width - (2 * pad_x))
    inner_h = max(1, height - (2 * pad_y))
    vals = [float(val) for _, val in points]
    min_v = min(vals)
    max_v = max(vals)
    span = max_v - min_v

    coords = []
    n = len(points)
    for idx, (label, val) in enumerate(points):
        x = pad_x + (inner_w * idx / (n - 1))
        if span == 0:
            y = pad_y + inner_h / 2.0
        else:
            y = pad_y + inner_h * (1.0 - (float(val) - min_v) / span)
        coords.append(
            {
                "label": label,
                "value": val,
                "x": round(x, 1),
                "y": round(y, 1),
            }
        )
    polyline_points = " ".join(f"{c['x']},{c['y']}" for c in coords)
    return {
        "width": width,
        "height": height,
        "unit": unit,
        "min_value": min(v for _, v in points),
        "max_value": max(v for _, v in points),
        "polyline_points": polyline_points,
        "points": coords,
        "points_count": len(coords),
    }


MAX_PHOTO_BYTES = 8 * 1024 * 1024


def _strip_jpeg_metadata(raw):
    if len(raw) < 4 or raw[:2] != b"\xff\xd8":
        return raw
    out = bytearray(b"\xff\xd8")
    pos = 2
    n = len(raw)
    while pos < n:
        if raw[pos] != 0xFF:
            out.extend(raw[pos:])
            break
        while pos < n and raw[pos] == 0xFF:
            pos += 1
        if pos >= n:
            break
        marker = raw[pos]
        pos += 1
        if marker == 0xDA:  # Start of Scan -> append image stream until EOF
            out.extend(b"\xff\xda")
            out.extend(raw[pos:])
            break
        if marker == 0xD9:  # EOI
            out.extend(b"\xff\xd9")
            break
        if marker == 0x00 or (0xD0 <= marker <= 0xD7):
            out.extend((0xFF, marker))
            continue
        if pos + 2 > n:
            break
        seg_len = struct.unpack(">H", raw[pos : pos + 2])[0]
        if seg_len < 2 or pos + seg_len > n:
            out.extend(raw[pos - 2 :])
            break
        # Strip APP1..APP15 (EXIF/XMP/IPTC) and COM (0xFE)
        if not ((0xE1 <= marker <= 0xEF) or marker == 0xFE):
            out.extend((0xFF, marker))
            out.extend(raw[pos : pos + seg_len])
        pos += seg_len
    return bytes(out)


def _strip_png_metadata(raw):
    sig = b"\x89PNG\r\n\x1a\n"
    if not raw.startswith(sig):
        return raw
    drop_chunks = {b"tEXt", b"zTXt", b"iTXt", b"eXIf", b"tIME"}
    out = bytearray(sig)
    pos = 8
    n = len(raw)
    while pos + 8 <= n:
        length = struct.unpack(">I", raw[pos : pos + 4])[0]
        ctype = raw[pos + 4 : pos + 8]
        total = 12 + length
        if pos + total > n:
            break
        if ctype not in drop_chunks:
            out.extend(raw[pos : pos + total])
        pos += total
        if ctype == b"IEND":
            break
    return bytes(out)


def _strip_webp_metadata(raw):
    if len(raw) < 12 or raw[:4] != b"RIFF" or raw[8:12] != b"WEBP":
        return raw
    drop_chunks = {b"EXIF", b"XMP "}
    body = bytearray(b"WEBP")
    pos = 12
    n = len(raw)
    while pos + 8 <= n:
        fourcc = raw[pos : pos + 4]
        size = struct.unpack("<I", raw[pos + 4 : pos + 8])[0]
        padded = size + (size & 1)
        if pos + 8 + padded > n:
            return raw
        if fourcc not in drop_chunks:
            body.extend(raw[pos : pos + 8 + padded])
        pos += 8 + padded
    return b"RIFF" + struct.pack("<I", len(body)) + bytes(body)


def _clean_and_validate_photo_bytes(uploaded_file):
    if uploaded_file is None:
        raise ValidationError("Selecciona un archivo de imagen.")
    raw = uploaded_file.read()
    if not raw or len(raw) > MAX_PHOTO_BYTES:
        raise ValidationError("La imagen debe pesar más de 0 bytes y como máximo 8 MB.")
    if raw.startswith(b"\xff\xd8"):
        return _strip_jpeg_metadata(raw), "jpg", "image/jpeg"
    if raw.startswith(b"\x89PNG\r\n\x1a\n"):
        return _strip_png_metadata(raw), "png", "image/png"
    if len(raw) >= 12 and raw[:4] == b"RIFF" and raw[8:12] == b"WEBP":
        return _strip_webp_metadata(raw), "webp", "image/webp"
    raise ValidationError("Formato no compatible. Sube una imagen real en formato JPEG, PNG o WEBP.")


def upload_progress_photo(
    *,
    actor,
    athlete_profile,
    uploaded_file,
    view=PhotoView.FRONT,
    taken_at=None,
    assessment=None,
    notes="",
):
    """Almacena una foto privada tras limpiar metadatos EXIF y validar permisos bajo categoría photos."""
    if view not in PhotoView.values:
        raise ValidationError("Plano fotográfico no válido.")
    if assessment is not None and assessment.athlete_id != athlete_profile.pk:
        raise ValidationError("La evaluación corporal indicada no pertenece a este atleta.")

    cleaned_bytes, ext, content_type = _clean_and_validate_photo_bytes(uploaded_file)

    with transaction.atomic():
        require_athlete_access(
            actor,
            athlete_profile,
            DataAccessGrant.Category.PHOTOS,
            require_edit=True,
            lock=True,
        )
        rel_path = f"{athlete_profile.pk}/{uuid.uuid4()}.{ext}"
        abs_path = Path(settings.PRIVATE_MEDIA_ROOT) / rel_path
        abs_path.parent.mkdir(parents=True, exist_ok=True)
        abs_path.write_bytes(cleaned_bytes)
        try:
            return ProgressPhoto.objects.create(
                athlete=athlete_profile,
                assessment=assessment,
                taken_at=taken_at or timezone.now(),
                view=view,
                relative_path=rel_path,
                content_type=content_type,
                file_size_bytes=len(cleaned_bytes),
                notes=(notes or "").strip()[:255],
                uploaded_by=actor,
            )
        except Exception:
            if abs_path.exists():
                abs_path.unlink()
            raise


def delete_progress_photo(*, actor, photo):
    """Elimina explícitamente una foto de progreso y su archivo privado tras validar permiso photos edit."""
    with transaction.atomic():
        locked = ProgressPhoto.objects.select_for_update().select_related("athlete__user").get(pk=photo.pk)
        require_athlete_access(
            actor,
            locked.athlete,
            DataAccessGrant.Category.PHOTOS,
            require_edit=True,
            lock=True,
        )
        abs_path = Path(settings.PRIVATE_MEDIA_ROOT) / locked.relative_path
        locked.delete()
        if abs_path.exists():
            abs_path.unlink()


def get_athlete_photos_data(athlete_profile):
    """Obtiene fotos privadas y pares comparativos Antes vs Después por vista."""
    photos = list(
        ProgressPhoto.objects.filter(athlete=athlete_profile)
        .select_related("uploaded_by", "assessment")
        .order_by("-taken_at", "-created_at")
    )
    comparisons = []
    for view_val, view_label in PhotoView.choices:
        subset = [p for p in photos if p.view == view_val]
        if len(subset) >= 2:
            comparisons.append(
                {
                    "view": view_val,
                    "view_label": view_label,
                    "earliest": subset[-1],
                    "latest": subset[0],
                    "count": len(subset),
                }
            )
    return {
        "photos": photos,
        "comparisons": comparisons,
        "total_photos": len(photos),
    }
