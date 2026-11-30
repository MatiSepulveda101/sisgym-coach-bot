from django.contrib import admin
from django.urls import include, path

from dashboard.views import service_worker_view

urlpatterns = [
    path("sw.js", service_worker_view, name="service_worker"),
    path("admin/", admin.site.urls),
    path("accounts/", include("accounts.urls")),
    path("coaching/", include("coaching.urls")),
    path("exercises/", include("exercises.urls")),
    path("training/", include("training.urls")),
    path("workouts/", include("workouts.urls")),
    path("measurements/", include("measurements.urls")),
    path("nutrition/", include("nutrition.urls")),
    path("wellness/", include("wellness.urls")),
    path("api/v1/", include("accounts.api_urls")),
    path("", include("dashboard.urls")),
]
