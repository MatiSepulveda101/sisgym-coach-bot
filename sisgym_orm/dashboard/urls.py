from django.urls import path
from . import views

app_name = "dashboard"
urlpatterns = [
    path("", views.home, name="home"),
    path("athlete/", views.panel, {"role": "athlete"}, name="athlete"),
    path("coach/", views.panel, {"role": "coach"}, name="coach"),
    path("switch-view/", views.switch_view, name="switch_view"),
]
