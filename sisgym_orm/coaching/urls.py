from django.urls import path

from . import views

app_name = "coaching"
urlpatterns = [
    path("invite/", views.invite_relationship, name="invite"),
    path("my-context/", views.my_context_view, name="my_context"),
    path("consolidado/", views.my_consolidation_view, name="my_consolidation"),
    path("relationships/<uuid:relationship_id>/accept/", views.accept_relationship_view, name="accept"),
    path("relationships/<uuid:relationship_id>/reject/", views.reject_relationship_view, name="reject"),
    path("relationships/<uuid:relationship_id>/end/", views.end_relationship_view, name="end"),
    path("relationships/<uuid:relationship_id>/permissions/", views.update_permissions_view, name="update_permissions"),
    path(
        "relationships/<uuid:relationship_id>/permissions/<str:category>/revoke/",
        views.revoke_permission_view,
        name="revoke_permission",
    ),
    path("athletes/<uuid:athlete_id>/", views.athlete_detail_view, name="athlete_detail"),
    path("athletes/<uuid:athlete_id>/consolidado/", views.athlete_consolidation_view, name="athlete_consolidation"),
    path("athletes/<uuid:athlete_id>/categories/<str:category>/", views.athlete_category_view, name="athlete_category"),
]
