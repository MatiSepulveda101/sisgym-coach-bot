from django.urls import path

from . import views

app_name = "measurements"

urlpatterns = [
    path("", views.my_measurements_view, name="my_measurements"),
    path("coach/", views.coach_measurements_list_view, name="coach_list"),
    path("athlete/<uuid:athlete_id>/", views.athlete_measurements_view, name="athlete_measurements"),
    path("assessments/<uuid:assessment_id>/", views.assessment_detail_view, name="assessment_detail"),
    path("photos/", views.my_photos_view, name="my_photos"),
    path("photos/athlete/<uuid:athlete_id>/", views.athlete_photos_view, name="athlete_photos"),
    path("photos/<uuid:photo_id>/file/", views.serve_private_photo_view, name="serve_photo"),
    path("photos/<uuid:photo_id>/delete/", views.delete_photo_view, name="delete_photo"),
]
