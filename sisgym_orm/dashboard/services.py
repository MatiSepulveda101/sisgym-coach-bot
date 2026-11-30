def available_views(user):
    if not user.is_authenticated:
        return []
    views = []
    if hasattr(user, "athlete_profile"):
        views.append(("athlete", "Atleta"))
    if hasattr(user, "coach_profile"):
        views.append(("coach", "Entrenador"))
    return views
