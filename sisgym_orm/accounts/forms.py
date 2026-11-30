from zoneinfo import available_timezones

from django import forms
from django.contrib.auth import password_validation
from django.contrib.auth.forms import AuthenticationForm, UserChangeForm, UserCreationForm
from django.core.exceptions import ValidationError

from .models import AthleteProfile, User

ROLE_CHOICE_OPTIONS = [
    ("athlete", "Atleta"),
    ("coach", "Entrenador"),
    ("both", "Ambos (Atleta y Entrenador)"),
]


class CleanLabelsMixin:
    def __init__(self, *args, **kwargs):
        kwargs.setdefault("label_suffix", "")
        super().__init__(*args, **kwargs)


class EmailAuthenticationForm(CleanLabelsMixin, AuthenticationForm):
    username = forms.EmailField(
        label="Correo electrónico",
        widget=forms.EmailInput(attrs={"autofocus": True, "autocomplete": "username", "placeholder": "tu@correo.com"}),
    )
    error_messages = {
        "invalid_login": "El correo o la contraseña no son correctos.",
        "inactive": "Esta cuenta no está activa.",
    }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["password"].widget.attrs.setdefault("placeholder", "••••••••")

    def clean_username(self):
        return User.objects.normalize_email(self.cleaned_data["username"])


class AdminUserCreationForm(UserCreationForm):
    class Meta(UserCreationForm.Meta):
        model = User
        fields = ("email", "first_name", "last_name", "timezone")


class AdminUserChangeForm(UserChangeForm):
    class Meta(UserChangeForm.Meta):
        model = User
        fields = "__all__"


class AthleteInlineForm(forms.ModelForm):
    create_profile = forms.BooleanField(
        label="Crear perfil de atleta",
        required=True,
        help_text="Marca esta casilla para crear el perfil, aunque no completes los datos opcionales.",
    )

    class Meta:
        model = AthleteProfile
        fields = ("create_profile", "birth_date", "training_started_on", "experience_level", "notes")

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        if not self.instance._state.adding:
            field = self.fields["create_profile"]
            field.initial = True
            field.disabled = True
            field.required = False
            field.label = "Perfil de atleta creado"
            field.help_text = "Este perfil ya existe."


class TimezoneForm(CleanLabelsMixin, forms.ModelForm):
    timezone = forms.ChoiceField(
        label="Zona horaria",
        choices=[(name, name) for name in sorted(available_timezones())],
    )

    class Meta:
        model = User
        fields = ("timezone",)


class PublicRegistrationForm(CleanLabelsMixin, forms.Form):
    first_name = forms.CharField(
        label="Nombre",
        max_length=150,
        widget=forms.TextInput(attrs={"autocomplete": "given-name", "placeholder": "Tu nombre"}),
    )
    last_name = forms.CharField(
        label="Apellidos (opcional)",
        max_length=150,
        required=False,
        widget=forms.TextInput(attrs={"autocomplete": "family-name", "placeholder": "Tus apellidos"}),
    )
    email = forms.EmailField(
        label="Correo electrónico",
        widget=forms.EmailInput(attrs={"autocomplete": "email", "placeholder": "tu@correo.com"}),
    )
    role_choice = forms.ChoiceField(
        label="Perfil inicial",
        choices=ROLE_CHOICE_OPTIONS,
        initial="athlete",
    )
    coach_display_name = forms.CharField(
        label="Nombre público de entrenador (opcional)",
        max_length=150,
        required=False,
        widget=forms.TextInput(attrs={"placeholder": "Si lo dejas vacío usaremos tu nombre"}),
    )
    coach_bio = forms.CharField(
        label="Especialidad o biografía (opcional)",
        max_length=1000,
        required=False,
        widget=forms.Textarea(attrs={"rows": 2, "placeholder": "Ejemplo: fuerza, hipertrofia, resistencia"}),
    )
    experience_level = forms.ChoiceField(
        label="Experiencia como atleta (opcional)",
        choices=AthleteProfile.ExperienceLevel.choices,
        initial=AthleteProfile.ExperienceLevel.UNSPECIFIED,
        required=False,
    )
    training_started_on = forms.DateField(
        label="Inicio de entrenamiento (opcional)",
        required=False,
        widget=forms.DateInput(attrs={"type": "date"}),
    )
    birth_date = forms.DateField(
        label="Fecha de nacimiento (opcional)",
        required=False,
        widget=forms.DateInput(attrs={"type": "date"}),
    )
    timezone = forms.ChoiceField(
        label="Zona horaria",
        choices=[(name, name) for name in sorted(available_timezones())],
        initial="America/Santiago",
    )
    password1 = forms.CharField(
        label="Contraseña",
        strip=False,
        widget=forms.PasswordInput(attrs={"autocomplete": "new-password", "placeholder": "Mínimo 8 caracteres"}),
    )
    password2 = forms.CharField(
        label="Confirmar contraseña",
        strip=False,
        widget=forms.PasswordInput(attrs={"autocomplete": "new-password", "placeholder": "Repite tu contraseña"}),
    )

    def clean_email(self):
        email = User.objects.normalize_email(self.cleaned_data["email"])
        if User.objects.filter(email=email).exists():
            raise ValidationError("Ya existe una cuenta registrada con este correo electrónico.")
        return email

    def clean(self):
        cleaned = super().clean()
        password1 = cleaned.get("password1")
        password2 = cleaned.get("password2")
        if password1 and password2 and password1 != password2:
            self.add_error("password2", "Las contraseñas no coinciden.")
            return cleaned
        if password1:
            candidate = User(
                email=cleaned.get("email") or "",
                first_name=(cleaned.get("first_name") or "").strip(),
                last_name=(cleaned.get("last_name") or "").strip(),
            )
            try:
                password_validation.validate_password(password1, candidate)
            except ValidationError as exc:
                self.add_error("password1", exc)
        return cleaned


class ProfileActivationForm(CleanLabelsMixin, forms.Form):
    role_choice = forms.ChoiceField(
        label="Perfil a activar",
        choices=[
            ("athlete", "Perfil de atleta"),
            ("coach", "Perfil de entrenador"),
            ("both", "Ambos perfiles"),
        ],
    )
    coach_display_name = forms.CharField(
        label="Nombre público de entrenador (opcional)",
        max_length=150,
        required=False,
        widget=forms.TextInput(attrs={"placeholder": "Si lo dejas vacío usaremos tu nombre"}),
    )
    coach_bio = forms.CharField(
        label="Biografía o especialidad (opcional)",
        max_length=1000,
        required=False,
        widget=forms.Textarea(attrs={"rows": 2}),
    )
    experience_level = forms.ChoiceField(
        label="Experiencia como atleta (opcional)",
        choices=AthleteProfile.ExperienceLevel.choices,
        initial=AthleteProfile.ExperienceLevel.UNSPECIFIED,
        required=False,
    )
    training_started_on = forms.DateField(
        label="Inicio de entrenamiento (opcional)",
        required=False,
        widget=forms.DateInput(attrs={"type": "date"}),
    )
    birth_date = forms.DateField(
        label="Fecha de nacimiento (opcional)",
        required=False,
        widget=forms.DateInput(attrs={"type": "date"}),
    )

    def __init__(self, *args, user=None, **kwargs):
        super().__init__(*args, **kwargs)
        if user is not None:
            has_athlete = hasattr(user, "athlete_profile")
            has_coach = hasattr(user, "coach_profile")
            if has_athlete and not has_coach:
                self.fields["role_choice"].choices = [("coach", "Perfil de entrenador")]
                self.fields["role_choice"].initial = "coach"
            elif has_coach and not has_athlete:
                self.fields["role_choice"].choices = [("athlete", "Perfil de atleta")]
                self.fields["role_choice"].initial = "athlete"
