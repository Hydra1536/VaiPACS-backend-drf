from django.urls import include, path

app_name = "app_audit"
urlpatterns = [
    path("v1/", include(("app_audit.v1_api.urls", "v1"), namespace="v1")),
]
