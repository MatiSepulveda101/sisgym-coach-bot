from workouts.models import WorkoutSession

from .services import available_views


def navigation(request):
    views = available_views(request.user)
    view_keys = [value for value, _ in views]
    session_view = request.session.get("active_view")
    effective_view = session_view if session_view in view_keys else (view_keys[0] if view_keys else None)
    active_workout = None
    if effective_view == "athlete" and getattr(request.user, "is_authenticated", False):
        active_workout = (
            WorkoutSession.objects.filter(athlete_id=request.user.pk, status=WorkoutSession.Status.IN_PROGRESS)
            .select_related("planned_session")
            .order_by("-started_at")
            .first()
        )
    return {
        "available_views": views,
        "active_view": session_view,
        "effective_view": effective_view,
        "active_in_progress_workout": active_workout,
    }
