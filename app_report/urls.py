from django.urls import include, path

app_name = "app_report"
urlpatterns = [
    path("v1/", include(("app_report.v1_api.urls", "v1"), namespace="v1")),
]
