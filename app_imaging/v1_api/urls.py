from django.urls import path

from app_imaging.v1_api.views.annotations_views import (
    AnnotationDetailView,
    InstanceAnnotationsView,
)
from app_imaging.v1_api.views.instances_views import (
    InstanceDeleteView,
    InstanceDicomView,
    InstanceThumbnailView,
    SeriesInstancesView,
)
from app_imaging.v1_api.views.unmatched_views import (
    ImportView,
    UnmatchedAttachView,
    UnmatchedDetailView,
    UnmatchedListView,
)
from app_imaging.v1_api.views.studies_views import (
    PriorStudiesView,
    SeriesTagView,
    StudyComparisonView,
    StudyCompleteView,
    StudyOverviewView,
    StudyReopenView,
)

app_name = "v1"

urlpatterns = [
    path("admin/import", ImportView.as_view(), name="admin-import"),
    path("admin/unmatched", UnmatchedListView.as_view(), name="admin-unmatched-list"),
    path(
        "admin/unmatched/<uuid:pk>",
        UnmatchedDetailView.as_view(),
        name="admin-unmatched-detail",
    ),
    path(
        "admin/unmatched/<uuid:pk>/attach",
        UnmatchedAttachView.as_view(),
        name="admin-unmatched-attach",
    ),
    path(
        "admin/studies/<uuid:pk>",
        StudyOverviewView.as_view(),
        name="admin-study-detail",
    ),
    path(
        "admin/studies/<uuid:pk>/complete",
        StudyCompleteView.as_view(),
        name="admin-study-complete",
    ),
    path(
        "admin/studies/<uuid:pk>/reopen",
        StudyReopenView.as_view(),
        name="admin-study-reopen",
    ),
    path(
        "admin/studies/<uuid:pk>/prior-studies",
        PriorStudiesView.as_view(),
        name="admin-study-prior-studies",
    ),
    path(
        "admin/studies/<uuid:pk>/comparison",
        StudyComparisonView.as_view(),
        name="admin-study-comparison",
    ),
    path(
        "admin/series/<uuid:pk>",
        SeriesTagView.as_view(),
        name="admin-series-detail",
    ),
    path(
        "admin/series/<uuid:pk>/instances",
        SeriesInstancesView.as_view(),
        name="admin-series-instances",
    ),
    path(
        "admin/instances/<uuid:pk>",
        InstanceDeleteView.as_view(),
        name="admin-instance-detail",
    ),
    path(
        "admin/instances/<uuid:pk>/dicom",
        InstanceDicomView.as_view(),
        name="admin-instance-dicom",
    ),
    path(
        "admin/instances/<uuid:pk>/thumbnail",
        InstanceThumbnailView.as_view(),
        name="admin-instance-thumbnail",
    ),
    path(
        "admin/instances/<uuid:pk>/annotations",
        InstanceAnnotationsView.as_view(),
        name="admin-instance-annotations",
    ),
    path(
        "admin/annotations/<uuid:pk>",
        AnnotationDetailView.as_view(),
        name="admin-annotation-detail",
    ),
]
