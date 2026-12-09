"""Helpers for the dispatch / share-link tests. Synthetic data only."""

import re
from datetime import date

from django.core.files.base import ContentFile
from django.core.files.storage import default_storage
from django.urls import reverse
from django.utils import timezone

from app_exchange.models import ExportSelection, ExportSelectionItem
from app_imaging.synthetic.dicomio import datasetToBytes
from app_imaging.test_utils import NAME_MARKER, makeDataset, makeInstance, makeStudy
from app_report.models import Report

EXAM_DAY = date(2026, 3, 1)
BIRTH = date(1943, 5, 17)  # 82 on EXAM_DAY
BIRTH_TEXT = "19430517"
PLANTED_MRN = "MRN-ZZ-PLANTED"
TOKEN_RE = re.compile(r"/exchange/v1/shared/([A-Za-z0-9_-]+)")


def previewUrl(study_id):
    return reverse(
        "app_exchange:v1:admin-study-dispatch-preview", kwargs={"pk": study_id}
    )


def dispatchesUrl(study_id):
    return reverse("app_exchange:v1:admin-study-dispatches", kwargs={"pk": study_id})


def retryUrl(dispatch_id):
    return reverse("app_exchange:v1:admin-dispatch-retry", kwargs={"pk": dispatch_id})


def manifestUrl(token):
    return reverse("app_exchange:v1:shared-manifest", kwargs={"token": token})


def instanceUrl(token, n):
    return reverse("app_exchange:v1:shared-instance", kwargs={"token": token, "n": n})


def makeSignedReport(study, user, version=1, status="signed"):
    return Report.objects.create(
        study=study,
        sections=[
            {"key": "findings", "title": "Findings", "text": "Synthetic finding."},
            {"key": "impression", "title": "Impression", "text": "Synthetic."},
        ],
        status=status,
        author=user,
        signed_at=None if status == "draft" else timezone.now(),
        signed_by=None if status == "draft" else user,
        version=version,
    )


def makeDispatchable(user, patient, instances=True, report="signed", day=EXAM_DAY):
    """A study with the 6 tagged series (one ready image each) and a signed report."""
    study = makeStudy(patient, user, day=day)
    if instances:
        for position, series in enumerate(study.series.order_by("display_order"), 1):
            makeInstance(series, user, sort_key=position)
    if report:
        makeSignedReport(study, user, status=report)
    return study


def plantedBytes(**overrides):
    """A synthetic DICOM file with the DOB, name, MRN and a private tag planted."""
    ds = makeDataset(
        patient_id=PLANTED_MRN,
        PatientBirthDate=BIRTH_TEXT,
        PatientBirthTime="101500",
        OtherPatientIDs="OLD-ZZ-1",
        PatientAge="082Y",
        PatientSex="F",
        StudyDate="20261130",
        StudyTime="101500",
        InstitutionName="Synthetic General",
        ReferringPhysicianName="Doe^Synthetic",
        StudyDescription=f"MRI for {NAME_MARKER}",
        ImageComments="DOB 1943-05-17",
        **overrides,
    )
    ds.add_new(0x00090010, "LO", "SYNTHETIC CREATOR")
    ds.add_new(0x00091010, "LO", BIRTH_TEXT)  # a private tag holding the DOB
    return datasetToBytes(ds)


def plantAll(study):
    """Overwrite every stored file of the study with a planted one (same keys)."""
    for instance in study.instances.all():
        default_storage.delete(instance.dicom_key)
        default_storage.save(instance.dicom_key, ContentFile(plantedBytes()))


def selectAll(study, user, skip_series=None):
    """A saved selection of every ready image (except one series' images)."""
    selection = ExportSelection.objects.create(study=study, updated_by=user)
    for series in study.series.all():
        if series == skip_series:
            continue
        for instance in series.instances.all():
            ExportSelectionItem.objects.create(selection=selection, instance=instance)
    return selection


def sendDispatch(client, study, key="idem-1", attest=True, **extra):
    return client.post(
        dispatchesUrl(study.pk),
        {"attest_no_identifiers": attest},
        format="json",
        HTTP_IDEMPOTENCY_KEY=key,
        **extra,
    )


def getToken(dispatch):
    """The raw share token, read from the HL7 body (the only place it is kept)."""
    return TOKEN_RE.search(dispatch.message.body).group(1)
