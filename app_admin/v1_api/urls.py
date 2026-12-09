from django.urls import path
from app_admin.v1_api.views.users_views import UsersView, SingleUserView
from app_admin.v1_api.views.roles_views import (
    PermissionCatalogueView,
    RoleDetailView,
    RoleListView,
    UserRolesView,
)

app_name = "v1"
urlpatterns = [
    path("users", UsersView.as_view(), name="user-list"),
    path("users/<int:pk>", SingleUserView.as_view(), name="user-detail"),
    path("users/<int:pk>/roles", UserRolesView.as_view(), name="user-roles"),
    path("permissions", PermissionCatalogueView.as_view(), name="permission-list"),
    path("roles", RoleListView.as_view(), name="role-list"),
    path("roles/<int:pk>", RoleDetailView.as_view(), name="role-detail"),
]
