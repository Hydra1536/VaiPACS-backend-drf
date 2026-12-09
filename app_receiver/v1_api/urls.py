from django.urls import path

from app_receiver.v1_api.views.inbox_views import Hl7InboxView
from app_receiver.v1_api.views.messages_views import (
    ReceiverInstanceView,
    ReceiverManifestView,
    ReceiverMessageDetailView,
    ReceiverMessageListView,
)

app_name = "v1"

urlpatterns = [
    path("hl7-inbox", Hl7InboxView.as_view(), name="hl7-inbox"),
    path("admin/messages", ReceiverMessageListView.as_view(), name="admin-messages"),
    path(
        "admin/messages/<uuid:pk>",
        ReceiverMessageDetailView.as_view(),
        name="admin-message-detail",
    ),
    path(
        "admin/messages/<uuid:pk>/manifest",
        ReceiverManifestView.as_view(),
        name="admin-message-manifest",
    ),
    path(
        "admin/messages/<uuid:pk>/instances/<int:n>",
        ReceiverInstanceView.as_view(),
        name="admin-message-instance",
    ),
]
