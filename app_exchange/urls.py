from django.urls import include, path

app_name = "app_exchange"
urlpatterns = [
    path("v1/", include(("app_exchange.v1_api.urls", "v1"), namespace="v1")),
]
