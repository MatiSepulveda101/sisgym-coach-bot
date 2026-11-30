from django.urls import path

from . import views

app_name = "workouts"
urlpatterns = [
    path("", views.workout_list_view, name="list"),
    path("volumen-muscular/", views.muscle_volume_view, name="muscle_volume"),
    path("coach/", views.coach_workout_list_view, name="coach_list"),
    path("coach/athletes/<uuid:athlete_id>/volumen-muscular/", views.coach_athlete_muscle_volume_view, name="coach_athlete_muscle_volume"),
    path("start-planned/<uuid:planned_session_id>/", views.start_planned_session_view, name="start_planned"),
    path("<uuid:session_id>/repeat/", views.repeat_session_view, name="repeat_session"),
    path("<uuid:session_id>/", views.session_detail_view, name="session_detail"),
]
