from django.urls import path

from app_ris.v1_api.views.orders_views import (
    OrderCancelView,
    OrderCreateView,
    OrderDetailView,
    ReadersView,
)
from app_ris.v1_api.views.patients_views import (
    PatientDetailView,
    PatientListCreateView,
)
from app_ris.v1_api.views.worklist_views import WorklistView

app_name = "v1"

urlpatterns = [
    path("admin/patients", PatientListCreateView.as_view(), name="admin-patient-list"),
    path(
        "admin/patients/<uuid:pk>",
        PatientDetailView.as_view(),
        name="admin-patient-detail",
    ),
    path("admin/orders", OrderCreateView.as_view(), name="admin-order-create"),
    path(
        "admin/orders/<uuid:pk>", OrderDetailView.as_view(), name="admin-order-detail"
    ),
    path(
        "admin/orders/<uuid:pk>/cancel",
        OrderCancelView.as_view(),
        name="admin-order-cancel",
    ),
    path("admin/worklist", WorklistView.as_view(), name="admin-worklist"),
    path("admin/readers", ReadersView.as_view(), name="admin-readers"),
]
