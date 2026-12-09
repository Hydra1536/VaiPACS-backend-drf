from django.urls import include, path

app_name = "app_receiver"
urlpatterns = [
    path("v1/", include(("app_receiver.v1_api.urls", "v1"), namespace="v1")),
]
