from django.urls import path

from . import views

app_name = "exercises"
urlpatterns = [
    path("", views.catalog_view, name="catalog"),
    path("api/picker/", views.picker_api_view, name="picker_api"),
    path("new/", views.create_or_edit_view, name="create"),
    path("<uuid:exercise_id>/", views.detail_view, name="detail"),
    path("<uuid:exercise_id>/edit/", views.create_or_edit_view, name="edit"),
]
