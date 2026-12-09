from django.urls import include, path

app_name = "app_imaging"
urlpatterns = [
    path("v1/", include(("app_imaging.v1_api.urls", "v1"), namespace="v1")),
]
