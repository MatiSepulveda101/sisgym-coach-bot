from django.urls import path

from . import views

app_name = "training"
urlpatterns = [
    path("my-plan/", views.my_plan_view, name="my_plan"),
    path("templates/", views.template_list_view, name="template_list"),
    path("templates/<uuid:template_id>/", views.template_detail_view, name="template_detail"),
    path("plans/", views.plan_list_view, name="plan_list"),
    path("plans/<uuid:plan_id>/", views.plan_detail_view, name="plan_detail"),
]
