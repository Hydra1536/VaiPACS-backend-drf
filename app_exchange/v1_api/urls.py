from django.urls import path

from app_exchange.v1_api.views.dispatch_views import (
    DispatchListCreateView,
    DispatchPreviewView,
    DispatchRetryView,
)
from app_exchange.v1_api.views.selection_views import ExportSelectionView
from app_exchange.v1_api.views.shared_views import (
    SharedInstanceView,
    SharedManifestView,
)

app_name = "v1"

urlpatterns = [
    path(
        "admin/studies/<uuid:pk>/export-selection",
        ExportSelectionView.as_view(),
        name="admin-study-export-selection",
    ),
    path(
        "admin/studies/<uuid:pk>/dispatch-preview",
        DispatchPreviewView.as_view(),
        name="admin-study-dispatch-preview",
    ),
    path(
        "admin/studies/<uuid:pk>/dispatches",
        DispatchListCreateView.as_view(),
        name="admin-study-dispatches",
    ),
    path(
        "admin/dispatches/<uuid:pk>/retry",
        DispatchRetryView.as_view(),
        name="admin-dispatch-retry",
    ),
    # public, token only (the token is masked in logs: app_conf/logging_conf.py)
    path("shared/<str:token>", SharedManifestView.as_view(), name="shared-manifest"),
    path(
        "shared/<str:token>/instances/<int:n>",
        SharedInstanceView.as_view(),
        name="shared-instance",
    ),
]
