from django.urls import path, include

app_name = "app_admin"
urlpatterns = [
    path("v1/", include(("app_admin.v1_api.urls", "v1"), namespace="v1")),
]
