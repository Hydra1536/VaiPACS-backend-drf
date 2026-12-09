from django.urls import path

from app_report.v1_api.views.reports_views import (
    ReportAddendumCreateView,
    ReportSignView,
    ReportTemplateListView,
    StudyReportView,
)

app_name = "v1"

urlpatterns = [
    path(
        "admin/report-templates",
        ReportTemplateListView.as_view(),
        name="admin-report-template-list",
    ),
    path(
        "admin/studies/<uuid:pk>/report",
        StudyReportView.as_view(),
        name="admin-study-report",
    ),
    path(
        "admin/reports/<uuid:pk>/sign",
        ReportSignView.as_view(),
        name="admin-report-sign",
    ),
    path(
        "admin/reports/<uuid:pk>/addenda",
        ReportAddendumCreateView.as_view(),
        name="admin-report-addenda",
    ),
]
