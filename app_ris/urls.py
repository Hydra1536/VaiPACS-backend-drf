from django.urls import include, path

app_name = "app_ris"
urlpatterns = [
    path("v1/", include(("app_ris.v1_api.urls", "v1"), namespace="v1")),
]
