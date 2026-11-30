from django.urls import path

from . import views

app_name = "wellness"

urlpatterns = [
    path("", views.my_wellness_view, name="my_wellness"),
    path("coach/", views.coach_wellness_list_view, name="coach_list"),
    path("athlete/<uuid:athlete_id>/", views.athlete_wellness_view, name="athlete_wellness"),
]
