from decimal import Decimal

from django import forms
from django.utils import timezone

from accounts.forms import CleanLabelsMixin

from .models import BodyAssessment, MeasurementSide, MeasurementType, MeasurementUnit, PhotoView


def _positive_decimal_field(label, *, step="0.1", placeholder=""):
    return forms.DecimalField(
        label=label,
        required=False,
        min_value=Decimal("0.001"),
        max_digits=12,
        decimal_places=3,
        widget=forms.NumberInput(attrs={"step": step, "min": "0.001", "placeholder": placeholder}),
    )


class BodyAssessmentForm(CleanLabelsMixin, forms.Form):
    measured_at = forms.DateTimeField(
        label="Fecha y hora de medición",
        required=False,
        input_formats=["%Y-%m-%dT%H:%M", "%Y-%m-%dT%H:%M:%S", "%Y-%m-%d %H:%M", "%Y-%m-%d"],
        widget=forms.DateTimeInput(attrs={"type": "datetime-local"}, format="%Y-%m-%dT%H:%M"),
    )
    protocol = forms.CharField(
        label="Protocolo utilizado (opcional)",
        max_length=100,
        required=False,
        widget=forms.TextInput(attrs={"placeholder": "Ej.: ISAK Nivel 1, Ayunas báscula doméstica"}),
    )
    instrument = forms.CharField(
        label="Instrumento (opcional)",
        max_length=150,
        required=False,
        widget=forms.TextInput(attrs={"placeholder": "Ej.: Báscula Tanita, Cinta Lufkin, Plicómetro Harpenden"}),
    )
    conditions = forms.CharField(
        label="Condiciones de la toma (opcional)",
        max_length=200,
        required=False,
        widget=forms.TextInput(attrs={"placeholder": "Ej.: En ayunas, primera hora de la mañana, post-descanso"}),
    )
    notes = forms.CharField(
        label="Notas generales (opcional)",
        required=False,
        widget=forms.Textarea(attrs={"rows": 2, "placeholder": "Observaciones clínicas, postura o referencias anatómicas"}),
    )

    # Carga rápida inicial opcional (unidad canónica fija por campo)
    weight_kg = _positive_decimal_field("Peso corporal (kg)", step="0.1", placeholder="Ej.: 78.5")
    height_cm = _positive_decimal_field("Estatura (cm)", step="0.1", placeholder="Ej.: 176.0")
    waist_cm = _positive_decimal_field("Cintura (cm)", step="0.1", placeholder="Ej.: 81.5")
    hip_cm = _positive_decimal_field("Cadera (cm)", step="0.1", placeholder="Ej.: 97.0")
    chest_cm = _positive_decimal_field("Pecho (cm)", step="0.1", placeholder="Ej.: 103.5")
    arm_right_cm = _positive_decimal_field("Brazo derecho (cm)", step="0.1", placeholder="Ej.: 36.5")
    arm_left_cm = _positive_decimal_field("Brazo izquierdo (cm)", step="0.1", placeholder="Ej.: 36.2")
    thigh_right_cm = _positive_decimal_field("Muslo derecho (cm)", step="0.1", placeholder="Ej.: 58.0")
    thigh_left_cm = _positive_decimal_field("Muslo izquierdo (cm)", step="0.1", placeholder="Ej.: 57.8")
    calf_right_cm = _positive_decimal_field("Pantorrilla derecha (cm)", step="0.1", placeholder="Ej.: 38.0")
    calf_left_cm = _positive_decimal_field("Pantorrilla izquierda (cm)", step="0.1", placeholder="Ej.: 37.9")
    skinfold_side = forms.ChoiceField(
        label="Lado de pliegues cutáneos",
        required=False,
        choices=[
            (MeasurementSide.RIGHT, "Derecho (estándar ISAK)"),
            (MeasurementSide.LEFT, "Izquierdo"),
            (MeasurementSide.NOT_APPLICABLE, "No aplica"),
        ],
        initial=MeasurementSide.RIGHT,
    )
    triceps_skinfold_mm = _positive_decimal_field("Pliegue tricipital (mm)", step="0.2", placeholder="Ej.: 11.4")
    subscapular_skinfold_mm = _positive_decimal_field("Pliegue subescapular (mm)", step="0.2", placeholder="Ej.: 13.0")
    abdominal_skinfold_mm = _positive_decimal_field("Pliegue abdominal (mm)", step="0.2", placeholder="Ej.: 16.8")

    QUICK_FIELD_SPECS = [
        ("weight_kg", "weight", MeasurementSide.NOT_APPLICABLE),
        ("height_cm", "height", MeasurementSide.NOT_APPLICABLE),
        ("waist_cm", "waist_circumference", MeasurementSide.NOT_APPLICABLE),
        ("hip_cm", "hip_circumference", MeasurementSide.NOT_APPLICABLE),
        ("chest_cm", "chest_circumference", MeasurementSide.NOT_APPLICABLE),
        ("arm_right_cm", "arm_circumference", MeasurementSide.RIGHT),
        ("arm_left_cm", "arm_circumference", MeasurementSide.LEFT),
        ("thigh_right_cm", "thigh_circumference", MeasurementSide.RIGHT),
        ("thigh_left_cm", "thigh_circumference", MeasurementSide.LEFT),
        ("calf_right_cm", "calf_circumference", MeasurementSide.RIGHT),
        ("calf_left_cm", "calf_circumference", MeasurementSide.LEFT),
        ("triceps_skinfold_mm", "triceps_skinfold", "skinfold_side"),
        ("subscapular_skinfold_mm", "subscapular_skinfold", "skinfold_side"),
        ("abdominal_skinfold_mm", "abdominal_skinfold", "skinfold_side"),
    ]

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        if not self.is_bound and not self.initial.get("measured_at"):
            self.initial["measured_at"] = timezone.localtime().strftime("%Y-%m-%dT%H:%M")

    def extract_readings_data(self):
        """Convierte los campos rápidos completados en diccionarios listos para create_body_assessment."""
        types_by_code = {
            mt.code: mt
            for mt in MeasurementType.objects.filter(
                code__in=[spec[1] for spec in self.QUICK_FIELD_SPECS],
                is_active=True,
            )
        }
        chosen_skinfold_side = self.cleaned_data.get("skinfold_side") or MeasurementSide.RIGHT
        readings = []
        for field_name, type_code, side_spec in self.QUICK_FIELD_SPECS:
            val = self.cleaned_data.get(field_name)
            mtype = types_by_code.get(type_code)
            if val is None or mtype is None:
                continue
            resolved_side = chosen_skinfold_side if side_spec == "skinfold_side" else side_spec
            readings.append(
                {
                    "measurement_type": mtype,
                    "value": val,
                    "unit": mtype.canonical_unit,
                    "side": resolved_side,
                }
            )
        return readings


class MeasurementReadingForm(CleanLabelsMixin, forms.Form):
    measurement_type = forms.ModelChoiceField(
        label="Tipo de medición",
        queryset=MeasurementType.objects.filter(is_active=True).order_by("display_order", "name"),
    )
    value = forms.DecimalField(
        label="Valor medido",
        min_value=Decimal("0.001"),
        max_digits=12,
        decimal_places=3,
        widget=forms.NumberInput(attrs={"step": "0.01", "min": "0.001", "placeholder": "Ej.: 78.4"}),
    )
    unit = forms.ChoiceField(
        label="Unidad",
        required=False,
        choices=[("", "Unidad canónica del sitio"), *MeasurementUnit.choices],
    )
    side = forms.ChoiceField(
        label="Lado",
        choices=MeasurementSide.choices,
        initial=MeasurementSide.NOT_APPLICABLE,
    )
    repetition_index = forms.IntegerField(
        label="Toma # (opcional)",
        required=False,
        min_value=1,
        widget=forms.NumberInput(attrs={"min": "1", "placeholder": "Automática (1, 2, 3...)"}),
    )
    notes = forms.CharField(
        label="Observación de lectura (opcional)",
        max_length=255,
        required=False,
        widget=forms.TextInput(attrs={"placeholder": "Ej.: Toma tras inspiración, brazo relajado"}),
    )


class ProgressPhotoForm(CleanLabelsMixin, forms.Form):
    view = forms.ChoiceField(label="Plano / vista", choices=PhotoView.choices, initial=PhotoView.FRONT)
    taken_at = forms.DateTimeField(
        label="Fecha y hora (opcional)",
        required=False,
        input_formats=["%Y-%m-%dT%H:%M", "%Y-%m-%dT%H:%M:%S", "%Y-%m-%d %H:%M", "%Y-%m-%d"],
        widget=forms.DateTimeInput(attrs={"type": "datetime-local"}, format="%Y-%m-%dT%H:%M"),
    )
    assessment = forms.ModelChoiceField(
        label="Evaluación corporal relacionada (opcional)",
        required=False,
        queryset=BodyAssessment.objects.none(),
    )
    image = forms.FileField(
        label="Archivo de imagen (JPEG, PNG o WEBP, máx. 8 MB)",
        widget=forms.ClearableFileInput(attrs={"accept": "image/jpeg,image/png,image/webp"}),
    )
    notes = forms.CharField(
        label="Observación (opcional)",
        max_length=255,
        required=False,
        widget=forms.TextInput(attrs={"placeholder": "Ej.: Luz matinal en ayunas, semana 4"}),
    )

    def __init__(self, *args, athlete_profile=None, **kwargs):
        super().__init__(*args, **kwargs)
        if not self.is_bound and not self.initial.get("taken_at"):
            self.initial["taken_at"] = timezone.localtime().strftime("%Y-%m-%dT%H:%M")
        if athlete_profile is not None:
            self.fields["assessment"].queryset = BodyAssessment.objects.filter(athlete=athlete_profile).order_by(
                "-measured_at"
            )[:25]
