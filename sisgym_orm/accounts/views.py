import secrets

from django.conf import settings
from django.contrib import messages
from django.contrib.auth import login
from django.contrib.auth.decorators import login_required
from django.contrib.auth.views import LoginView
from django.core.exceptions import PermissionDenied, ValidationError
from django.shortcuts import redirect, render
from django.views.decorators.http import require_GET, require_http_methods, require_POST

from .forms import EmailAuthenticationForm, ProfileActivationForm, PublicRegistrationForm, TimezoneForm
from .models import AthleteProfile, CoachProfile
from .services import (
    apply_role_profiles,
    authenticate_or_create_google_user,
    build_google_authorization_url,
    exchange_google_code_for_userinfo,
    get_google_redirect_uri,
    register_user_with_email,
)


class EmailLoginView(LoginView):
    template_name = "accounts/login.html"
    authentication_form = EmailAuthenticationForm
    redirect_authenticated_user = True

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context["google_oauth_enabled"] = settings.GOOGLE_OAUTH_ENABLED
        return context


@require_http_methods(["GET", "POST"])
def register(request):
    if request.user.is_authenticated:
        return redirect("dashboard:home")

    form = PublicRegistrationForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        data = form.cleaned_data
        try:
            user = register_user_with_email(
                email=data["email"],
                password=data["password1"],
                first_name=data["first_name"],
                last_name=data["last_name"],
                timezone_name=data["timezone"],
                role_choice=data["role_choice"],
                coach_display_name=data["coach_display_name"],
                coach_bio=data["coach_bio"],
                experience_level=data["experience_level"],
                birth_date=data["birth_date"],
                training_started_on=data["training_started_on"],
            )
        except ValidationError as exc:
            for message_text in exc.messages:
                form.add_error(None, message_text)
        else:
            login(request, user, backend="django.contrib.auth.backends.ModelBackend")
            request.session["active_view"] = "coach" if data["role_choice"] == "coach" else "athlete"
            messages.success(request, "Tu cuenta fue creada correctamente. ¡Bienvenido a SisGym!")
            return redirect("dashboard:home")

    return render(
        request,
        "accounts/register.html",
        {"form": form, "google_oauth_enabled": settings.GOOGLE_OAUTH_ENABLED},
    )


@require_POST
def google_login(request):
    if request.user.is_authenticated:
        return redirect("dashboard:home")
    if not settings.GOOGLE_OAUTH_ENABLED:
        messages.error(
            request,
            "El acceso con Google aún no está configurado en este entorno "
            "(requiere GOOGLE_OAUTH_CLIENT_ID y GOOGLE_OAUTH_CLIENT_SECRET en .env). "
            "Puedes crear tu cuenta con tu correo electrónico.",
        )
        return redirect("accounts:register")

    role_choice = request.POST.get("role_choice", "")
    auth_url = build_google_authorization_url(request, role_choice=role_choice)
    return redirect(auth_url)


@require_GET
def google_callback(request):
    if request.user.is_authenticated:
        return redirect("dashboard:home")
    if not settings.GOOGLE_OAUTH_ENABLED:
        messages.error(request, "El acceso con Google no está habilitado.")
        return redirect("accounts:login")

    expected_state = request.session.pop("google_oauth_state", None)
    code_verifier = request.session.pop("google_oauth_verifier", None)
    role_choice = request.session.pop("google_oauth_role", "")

    if request.GET.get("error"):
        messages.error(request, "No se completó el inicio de sesión con Google.")
        return redirect("accounts:login")

    received_state = request.GET.get("state") or ""
    code = request.GET.get("code") or ""
    if not expected_state or not received_state or not secrets.compare_digest(expected_state, received_state):
        messages.error(request, "La sesión de verificación con Google no es válida o expiró. Inténtalo de nuevo.")
        return redirect("accounts:login")
    if not code:
        messages.error(request, "Google no devolvió un código de autorización válido.")
        return redirect("accounts:login")

    try:
        userinfo = exchange_google_code_for_userinfo(
            code=code,
            code_verifier=code_verifier,
            redirect_uri=get_google_redirect_uri(request),
        )
        user, created = authenticate_or_create_google_user(userinfo=userinfo, role_choice=role_choice)
    except ValidationError as exc:
        messages.error(request, " ".join(exc.messages))
        return redirect("accounts:login")

    login(request, user, backend="django.contrib.auth.backends.ModelBackend")
    has_athlete = AthleteProfile.objects.filter(user=user).exists()
    has_coach = CoachProfile.objects.filter(user=user).exists()
    if role_choice == "coach" and has_coach:
        request.session["active_view"] = "coach"
    elif has_athlete:
        request.session["active_view"] = "athlete"
    elif has_coach:
        request.session["active_view"] = "coach"

    if not has_athlete and not has_coach:
        messages.info(request, "Cuenta conectada con Google. Elige tu perfil para comenzar.")
    elif created:
        messages.success(request, "Tu cuenta con Google se creó correctamente.")
    else:
        messages.success(request, "Sesión iniciada con Google.")
    return redirect("dashboard:home")


@login_required
@require_POST
def activate_profile(request):
    form = ProfileActivationForm(request.POST, user=request.user)
    next_target = request.POST.get("next_target") or "dashboard:home"
    if next_target not in ("dashboard:home", "accounts:preferences"):
        next_target = "dashboard:home"

    if not form.is_valid():
        messages.error(request, "Revisa los datos ingresados para activar el perfil.")
        return redirect(next_target)

    data = form.cleaned_data
    try:
        apply_role_profiles(
            request.user,
            role_choice=data["role_choice"],
            coach_display_name=data["coach_display_name"],
            coach_bio=data["coach_bio"],
            experience_level=data["experience_level"],
            birth_date=data["birth_date"],
            training_started_on=data["training_started_on"],
        )
    except PermissionDenied as exc:
        return render(request, "dashboard/forbidden.html", {"forbidden_reason": str(exc)}, status=403)
    except ValidationError as exc:
        messages.error(request, " ".join(exc.messages))
        return redirect(next_target)

    if data["role_choice"] == "coach":
        request.session["active_view"] = "coach"
    elif data["role_choice"] in ("athlete", "both") and "active_view" not in request.session:
        request.session["active_view"] = "athlete"

    messages.success(request, "Perfil activado correctamente.")
    return redirect(next_target)


@login_required
def preferences(request):
    from datetime import timedelta
    from django.utils import timezone
    from .models import ApiAccessToken

    form = TimezoneForm(request.POST if request.method == "POST" and request.POST.get("action") in (None, "", "save_timezone") else None, instance=request.user)
    if request.method == "POST":
        action = request.POST.get("action") or "save_timezone"
        if action == "save_timezone" and form.is_valid():
            user = form.save(commit=False)
            user.save(update_fields=["timezone", "updated_at"])
            messages.success(request, "Tu zona horaria se guardó correctamente.")
            return redirect("accounts:preferences")
        elif action == "create_api_token":
            tok_name = (request.POST.get("token_name") or "").strip() or "Asistente IA"
            selected_scopes = request.POST.getlist("scopes")
            raw_days = (request.POST.get("expires_days") or "").strip()
            expires_at = None
            if raw_days:
                try:
                    days = max(1, min(int(raw_days), 3650))
                    expires_at = timezone.now() + timedelta(days=days)
                except ValueError:
                    expires_at = None
            tok_obj, raw_token = ApiAccessToken.issue_token(
                user=request.user,
                name=tok_name,
                scopes=selected_scopes,
                expires_at=expires_at,
            )
            request.session["newly_created_api_token"] = raw_token
            messages.success(request, f"Token «{tok_obj.name}» generado. Cópialo ahora; no se volverá a mostrar.")
            return redirect("accounts:preferences")
        elif action == "revoke_api_token":
            tok_obj = ApiAccessToken.objects.filter(pk=request.POST.get("token_id"), user=request.user).first()
            if tok_obj is not None:
                tok_obj.revoke()
                messages.success(request, f"Token «{tok_obj.name}» revocado.")
            return redirect("accounts:preferences")

    has_athlete = AthleteProfile.objects.filter(user=request.user).exists()
    has_coach = CoachProfile.objects.filter(user=request.user).exists()
    activation_form = None if (has_athlete and has_coach) else ProfileActivationForm(user=request.user)
    new_api_token = request.session.pop("newly_created_api_token", None)
    api_tokens = list(ApiAccessToken.objects.filter(user=request.user).order_by("-created_at"))
    return render(
        request,
        "accounts/preferences.html",
        {
            "form": form,
            "has_athlete_profile": has_athlete,
            "has_coach_profile": has_coach,
            "activation_form": activation_form,
            "api_tokens": api_tokens,
            "api_scope_choices": ApiAccessToken.SCOPE_CHOICES,
            "new_api_token": new_api_token,
        },
    )
