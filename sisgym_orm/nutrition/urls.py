from django.urls import path

from . import views

app_name = "nutrition"

urlpatterns = [
    path("", views.my_nutrition_view, name="my_nutrition"),
    path("coach/", views.coach_nutrition_list_view, name="coach_list"),
    path("athlete/<uuid:athlete_id>/", views.athlete_nutrition_view, name="athlete_nutrition"),
    path("api/foods/", views.food_picker_api_view, name="food_picker_api"),
]
