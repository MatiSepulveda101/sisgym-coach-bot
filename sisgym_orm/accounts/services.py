import base64
import hashlib
import json
import secrets
import urllib.error
import urllib.parse
import urllib.request

from django.conf import settings
from django.contrib.auth.password_validation import validate_password
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import IntegrityError, transaction
from django.urls import reverse
from django.utils import timezone

from .models import AthleteProfile, CoachProfile, User

GOOGLE_AUTH_ENDPOINT = "https://accounts.google.com/o/oauth2/v2/auth"
GOOGLE_TOKEN_ENDPOINT = "https://oauth2.googleapis.com/token"
GOOGLE_USERINFO_ENDPOINT = "https://openidconnect.googleapis.com/v1/userinfo"


def apply_role_profiles(
    user,
    *,
    role_choice,
    coach_display_name="",
    coach_bio="",
    experience_level=None,
    birth_date=None,
    training_started_on=None,
    athlete_notes="",
):
    """Crea de forma idempotente los perfiles deportivos solicitados para un usuario activo."""
    if role_choice not in ("athlete", "coach", "both"):
        raise ValidationError("Selecciona un perfil válido (atleta, entrenador o ambos).")

    with transaction.atomic():
        locked_user = User.objects.select_for_update().get(pk=user.pk)
        if not locked_user.is_active:
            raise PermissionDenied("Tu cuenta no está activa.")

        if role_choice in ("athlete", "both") and not AthleteProfile.objects.filter(user=locked_user).exists():
            AthleteProfile.objects.create(
                user=locked_user,
                experience_level=experience_level or AthleteProfile.ExperienceLevel.UNSPECIFIED,
                birth_date=birth_date,
                training_started_on=training_started_on,
                notes=(athlete_notes or "").strip(),
            )

        if role_choice in ("coach", "both") and not CoachProfile.objects.filter(user=locked_user).exists():
            fallback_name = locked_user.get_full_name() or locked_user.email.split("@")[0]
            resolved_display_name = ((coach_display_name or "").strip() or fallback_name)[:150]
            CoachProfile.objects.create(
                user=locked_user,
                display_name=resolved_display_name,
                bio=(coach_bio or "").strip(),
            )


def register_user_with_email(
    *,
    email,
    password,
    first_name,
    last_name="",
    timezone_name="America/Santiago",
    role_choice="athlete",
    coach_display_name="",
    coach_bio="",
    experience_level=None,
    birth_date=None,
    training_started_on=None,
    athlete_notes="",
):
    """Registra una nueva cuenta con correo y contraseña y crea sus perfiles iniciales."""
    if role_choice not in ("athlete", "coach", "both"):
        raise ValidationError("Selecciona un perfil válido.")

    normalized_email = User.objects.normalize_email(email)
    if not normalized_email:
        raise ValidationError("Ingresa un correo electrónico válido.")

    clean_first = (first_name or "").strip()
    clean_last = (last_name or "").strip()
    candidate = User(email=normalized_email, first_name=clean_first, last_name=clean_last, timezone=timezone_name)
    validate_password(password, candidate)

    try:
        with transaction.atomic():
            if User.objects.filter(email=normalized_email).exists():
                raise ValidationError("Ya existe una cuenta registrada con este correo electrónico.")

            user = User.objects.create_user(
                email=normalized_email,
                password=password,
                first_name=clean_first,
                last_name=clean_last,
                timezone=timezone_name,
                registration_source=User.RegistrationSource.SELF_EMAIL,
            )
            apply_role_profiles(
                user,
                role_choice=role_choice,
                coach_display_name=coach_display_name,
                coach_bio=coach_bio,
                experience_level=experience_level,
                birth_date=birth_date,
                training_started_on=training_started_on,
                athlete_notes=athlete_notes,
            )
            return user
    except IntegrityError as exc:
        raise ValidationError("Ya existe una cuenta registrada con este correo electrónico.") from exc


def get_google_redirect_uri(request):
    if settings.GOOGLE_OAUTH_REDIRECT_URI:
        return settings.GOOGLE_OAUTH_REDIRECT_URI
    return request.build_absolute_uri(reverse("accounts:google_callback"))


def build_google_authorization_url(request, *, role_choice=""):
    """Genera URL de autorización de Google OAuth 2.0 con state CSRF y PKCE S256."""
    state = secrets.token_urlsafe(32)
    code_verifier = secrets.token_urlsafe(48)
    challenge_digest = hashlib.sha256(code_verifier.encode("ascii")).digest()
    code_challenge = base64.urlsafe_b64encode(challenge_digest).rstrip(b"=").decode("ascii")

    request.session["google_oauth_state"] = state
    request.session["google_oauth_verifier"] = code_verifier
    request.session["google_oauth_role"] = role_choice if role_choice in ("athlete", "coach", "both") else ""

    params = {
        "client_id": settings.GOOGLE_OAUTH_CLIENT_ID,
        "redirect_uri": get_google_redirect_uri(request),
        "response_type": "code",
        "scope": "openid email profile",
        "state": state,
        "code_challenge": code_challenge,
        "code_challenge_method": "S256",
        "prompt": "select_account",
    }
    return f"{GOOGLE_AUTH_ENDPOINT}?{urllib.parse.urlencode(params)}"


def exchange_google_code_for_userinfo(*, code, code_verifier, redirect_uri):
    """Intercambia el código de Google por información verificada del usuario sin registrar tokens."""
    payload = {
        "code": code,
        "client_id": settings.GOOGLE_OAUTH_CLIENT_ID,
        "client_secret": settings.GOOGLE_OAUTH_CLIENT_SECRET,
        "redirect_uri": redirect_uri,
        "grant_type": "authorization_code",
    }
    if code_verifier:
        payload["code_verifier"] = code_verifier

    token_request = urllib.request.Request(
        GOOGLE_TOKEN_ENDPOINT,
        data=urllib.parse.urlencode(payload).encode("utf-8"),
        headers={"Content-Type": "application/x-www-form-urlencoded", "Accept": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(token_request, timeout=10) as response:
            token_data = json.loads(response.read().decode("utf-8"))
    except (urllib.error.URLError, TimeoutError, ValueError) as exc:
        raise ValidationError("No se pudo validar el acceso con Google. Inténtalo nuevamente.") from exc

    access_token = token_data.get("access_token")
    if not access_token:
        raise ValidationError("Google no devolvió un acceso válido. Inténtalo nuevamente.")

    userinfo_request = urllib.request.Request(
        GOOGLE_USERINFO_ENDPOINT,
        headers={"Authorization": f"Bearer {access_token}", "Accept": "application/json"},
        method="GET",
    )
    try:
        with urllib.request.urlopen(userinfo_request, timeout=10) as response:
            return json.loads(response.read().decode("utf-8"))
    except (urllib.error.URLError, TimeoutError, ValueError) as exc:
        raise ValidationError("No se pudo obtener el perfil verificado de Google.") from exc


def authenticate_or_create_google_user(*, userinfo, role_choice="", coach_display_name=""):
    """Autentica o crea un usuario verificado desde Google OAuth y aplica perfiles si se eligieron."""
    raw_sub = (userinfo.get("sub") or "").strip()
    raw_email = userinfo.get("email") or ""
    email_verified = userinfo.get("email_verified") is True

    if not raw_sub or not raw_email:
        raise ValidationError("Google no proporcionó un identificador y correo electrónico válidos.")
    if not email_verified:
        raise ValidationError("Tu cuenta de Google debe tener un correo electrónico verificado.")

    normalized_email = User.objects.normalize_email(raw_email)
    given_name = (userinfo.get("given_name") or "").strip()[:150]
    family_name = (userinfo.get("family_name") or "").strip()[:150]

    with transaction.atomic():
        by_sub = User.objects.select_for_update().filter(google_sub=raw_sub).first()
        by_email = User.objects.select_for_update().filter(email=normalized_email).first()

        if by_sub is not None and by_email is not None and by_sub.pk != by_email.pk:
            raise ValidationError("El correo de Google ya está asociado a otra cuenta distinta.")

        user = by_sub or by_email
        if user is not None:
            if not user.is_active:
                raise ValidationError("Esta cuenta no está activa.")
            if user.google_sub and user.google_sub != raw_sub:
                raise ValidationError("Esta cuenta ya está vinculada a otra identidad de Google.")

            update_fields = []
            if user.google_sub != raw_sub:
                user.google_sub = raw_sub
                update_fields.append("google_sub")
            if user.email_verified_at is None:
                user.email_verified_at = timezone.now()
                update_fields.append("email_verified_at")
            if not user.first_name and given_name:
                user.first_name = given_name
                update_fields.append("first_name")
            if not user.last_name and family_name:
                user.last_name = family_name
                update_fields.append("last_name")
            if update_fields:
                update_fields.append("updated_at")
                user.save(update_fields=update_fields)

            if role_choice in ("athlete", "coach", "both"):
                apply_role_profiles(user, role_choice=role_choice, coach_display_name=coach_display_name)
            return user, False

        user = User.objects.create_user(
            email=normalized_email,
            password=None,
            first_name=given_name,
            last_name=family_name,
            registration_source=User.RegistrationSource.GOOGLE_OAUTH,
            google_sub=raw_sub,
            email_verified_at=timezone.now(),
        )
        if role_choice in ("athlete", "coach", "both"):
            apply_role_profiles(user, role_choice=role_choice, coach_display_name=coach_display_name)
        return user, True
