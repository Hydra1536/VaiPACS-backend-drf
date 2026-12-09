from django.db.models import Prefetch
from django.utils import timezone
from rest_framework.exceptions import PermissionDenied

from app_imaging.utils import setOrderStatus
from app_report.enums import ReportStatusEnum
from app_report.models import Report, ReportAddendum, ReportTemplate
from app_ris.enums import OrderStatusEnum

NOT_AUTHOR_MSG = "Only the author can do this."
# no active template for the procedure: the minimum report
FALLBACK_SECTIONS = [
    {"key": "findings", "title": "Findings", "default_text": ""},
    {"key": "impression", "title": "Impression", "default_text": ""},
]
SIGN_REQUIRED_KEYS = ("findings", "impression")


def sectionsFromTemplate(template) -> list[dict]:
    """First save: the template's sections (None: Findings + Impression), text = default_text."""
    source = template.sections if template is not None else FALLBACK_SECTIONS
    return [
        {"key": item["key"], "title": item["title"], "text": item["default_text"]}
        for item in source
    ]


def getDefaultTemplate(procedure):
    """The single active template for the procedure; None when there are none or several."""
    templates = list(
        ReportTemplate.objects.filter(procedure=procedure, is_active=True)[:2]
    )
    return templates[0] if len(templates) == 1 else None


def mergeSections(stored, submitted) -> list[dict] | None:
    """stored's keys, titles and order with the submitted text; None when the keys differ."""
    texts = {item["key"]: item["text"] for item in submitted}
    if set(texts) != {item["key"] for item in stored}:
        return None
    return [
        {"key": item["key"], "title": item["title"], "text": texts[item["key"]]}
        for item in stored
    ]


def assertAuthor(report, user):
    """Only the draft's author may save or sign it (403 not_author)."""
    if report.author_id != user.pk:
        raise PermissionDenied(NOT_AUTHOR_MSG, code="not_author")


def signReport(report, study, user) -> tuple[int, list]:
    """
    The sign writes: report signed by user (version +1), study locked, order
    reported. The caller holds lockStudy(study) and has checked draft, author,
    version, order ready_for_read and the required sections. Returns
    (old_version, order_status_change) for the audit row.
    """
    now = timezone.now()
    old_version = report.version
    report.status = ReportStatusEnum.SIGNED.value
    report.signed_at = now
    report.signed_by = user
    report.version += 1
    report.save(
        update_fields=["status", "signed_at", "signed_by", "version", "updated_at"]
    )
    study.locked_at = now
    study.save(update_fields=["locked_at", "updated_at"])
    return old_version, setOrderStatus(study.order, OrderStatusEnum.REPORTED.value)


def addReportAddendum(report, text, user) -> tuple[ReportAddendum, int]:
    """
    A signed addendum by user; the report becomes amended (version +1). The caller
    holds lockStudy(report.study) and has checked the report is not a draft.
    Returns (addendum, old_version) for the audit row.
    """
    addendum = ReportAddendum.objects.create(
        report=report, text=text, author=user, signed_at=timezone.now()
    )
    old_version = report.version
    report.status = ReportStatusEnum.AMENDED.value
    report.version += 1
    report.save(update_fields=["status", "version", "updated_at"])
    return addendum, old_version


def getReportQueryset():
    return Report.objects.select_related(
        "template", "author", "signed_by"
    ).prefetch_related(
        Prefetch(
            "addenda",
            queryset=ReportAddendum.objects.select_related("author").order_by(
                "signed_at", "id"
            ),
        )
    )
