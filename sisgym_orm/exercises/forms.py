from django import forms

from accounts.forms import CleanLabelsMixin

from .models import Equipment, Exercise, MuscleGroup


class ExerciseForm(CleanLabelsMixin, forms.Form):
    name = forms.CharField(
        label="Nombre del ejercicio",
        max_length=150,
        widget=forms.TextInput(attrs={"placeholder": "Ejemplo: Press inclinado con mancuernas"}),
    )
    parent_variant = forms.ModelChoiceField(
        label="Variante de (ejercicio base opcional)",
        queryset=Exercise.objects.none(),
        required=False,
    )
    primary_muscle_group = forms.ModelChoiceField(
        label="Grupo muscular principal",
        queryset=MuscleGroup.objects.filter(is_active=True),
    )
    secondary_muscle_groups = forms.ModelMultipleChoiceField(
        label="Grupos musculares secundarios (opcional)",
        queryset=MuscleGroup.objects.filter(is_active=True),
        required=False,
        widget=forms.CheckboxSelectMultiple,
    )
    equipment = forms.ModelMultipleChoiceField(
        label="Equipamiento requerido (opcional)",
        queryset=Equipment.objects.filter(is_active=True),
        required=False,
        widget=forms.CheckboxSelectMultiple,
    )
    tracking_type = forms.ChoiceField(label="Tipo de registro", choices=Exercise.TrackingType.choices)
    load_type = forms.ChoiceField(label="Tipo de carga", choices=Exercise.LoadType.choices)
    movement_pattern = forms.ChoiceField(label="Patrón de movimiento", choices=Exercise.MovementPattern.choices)
    mechanic_type = forms.ChoiceField(label="Mecánica articular", choices=Exercise.MechanicType.choices)
    force_type = forms.ChoiceField(label="Dirección de fuerza", choices=Exercise.ForceType.choices)
    difficulty_level = forms.ChoiceField(label="Complejidad técnica", choices=Exercise.DifficultyLevel.choices)
    is_unilateral = forms.BooleanField(label="Ejercicio unilateral (se registra por lado)", required=False)
    default_grip = forms.CharField(
        label="Agarre habitual (opcional)",
        max_length=120,
        required=False,
        widget=forms.TextInput(attrs={"placeholder": "Prono, neutro, supino, ancho de hombros..."}),
    )
    default_stance = forms.CharField(
        label="Postura / apoyo habitual (opcional)",
        max_length=120,
        required=False,
        widget=forms.TextInput(attrs={"placeholder": "De pie, sentado, pies a anchura de cadera..."}),
    )
    recommended_tempo = forms.CharField(
        label="Tempo recomendado (opcional)",
        max_length=32,
        required=False,
        widget=forms.TextInput(attrs={"placeholder": "Ejemplo: 3-1-1-0"}),
    )
    load_convention_note = forms.CharField(
        label="Convención de carga y registro (opcional)",
        required=False,
        widget=forms.Textarea(attrs={"rows": 2, "placeholder": "Si lo dejas vacío generaremos la convención estándar automáticamente"}),
    )
    description = forms.CharField(
        label="Descripción general (opcional)",
        required=False,
        widget=forms.Textarea(attrs={"rows": 2}),
    )
    setup_instructions = forms.CharField(
        label="Preparación e instalación (opcional)",
        required=False,
        widget=forms.Textarea(attrs={"rows": 2}),
    )
    instructions = forms.CharField(
        label="Instrucciones de ejecución (opcional)",
        required=False,
        widget=forms.Textarea(attrs={"rows": 3}),
    )
    coaching_cues = forms.CharField(
        label="Claves técnicas / cues (opcional)",
        required=False,
        widget=forms.Textarea(attrs={"rows": 2}),
    )
    common_mistakes = forms.CharField(
        label="Errores frecuentes (opcional)",
        required=False,
        widget=forms.Textarea(attrs={"rows": 2}),
    )
    safety_notes = forms.CharField(
        label="Precauciones de seguridad (opcional)",
        required=False,
        widget=forms.Textarea(attrs={"rows": 2}),
    )
    video_url = forms.URLField(
        label="Video demostrativo URL (opcional)",
        required=False,
        widget=forms.URLInput(attrs={"placeholder": "https://..."}),
    )
    visibility = forms.ChoiceField(
        label="Visibilidad",
        choices=Exercise.Visibility.choices,
        initial=Exercise.Visibility.PRIVATE,
        required=False,
    )

    def __init__(self, *args, user=None, visible_exercises=None, instance=None, **kwargs):
        super().__init__(*args, **kwargs)
        if visible_exercises is not None:
            qs = visible_exercises
            if instance is not None:
                qs = qs.exclude(pk=instance.pk)
            self.fields["parent_variant"].queryset = qs
        if user is None or not user.is_staff:
            self.fields["visibility"].choices = [(Exercise.Visibility.PRIVATE, "Privado (solo tú y tus planes)")]
            self.fields["visibility"].initial = Exercise.Visibility.PRIVATE
