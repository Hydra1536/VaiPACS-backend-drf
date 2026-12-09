from django.urls import include, path

app_name = "app_auth"

urlpatterns = [
    path("v1/", include(("app_auth.v1_api.urls", "v1"), namespace="v1")),
]
