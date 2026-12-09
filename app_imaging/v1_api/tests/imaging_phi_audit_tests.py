"""PHI never reaches audit rows, logs, URLs or error bodies; every write/read is audited."""

import json
import logging
import uuid
from datetime import date

import pytest
from django.urls import reverse

from app_audit import actions as audit_actions
from app_audit.models import AuditLog
from app_imaging.test_utils import (
    NAME_MARKER,
    getSeries,
    makeDicomBytes,
    makeInstance,
    makeStudy,
    uploadFile,
)
from app_ris.test_utils import PHI_MARKER, makeOrder, makePatient, makeStaff

MRN = "MRN-ZZ7001"
FILE_NAME = "ZZFILEMARKER-jane-roe.dcm"
INDICATION = f"{PHI_MARKER} indication"


def studyUrl(name, pk):
    return reverse(f"app_imaging:v1:admin-study-{name}", kwargs={"pk": pk})


def seriesUrl(pk):
    return reverse("app_imaging:v1:admin-series-instances", kwargs={"pk": pk})


def tagUrl(pk):
    return reverse("app_imaging:v1:admin-series-detail", kwargs={"pk": pk})


@pytest.mark.django_db
def test_full_imaging_workflow_leaks_no_phi(django_capture_on_commit_callbacks, caplog):
    tech_user, tech = makeStaff("Technologist")
    _, radiologist = makeStaff("Radiologist")
    patient = makePatient(
        tech_user,
        mrn=MRN,
        first_name=PHI_MARKER,
        last_name=NAME_MARKER,
        birth_date="1971-02-03",
    )
    prior = makeStudy(
        patient, tech_user, day=date(2026, 1, 1), clinical_indication=INDICATION
    )
    makeInstance(getSeries(prior), tech_user)
    current = makeStudy(
        patient, tech_user, day=date(2026, 2, 1), clinical_indication=INDICATION
    )
    placeholder = getSeries(current)  # the stroke tag moves to the uploaded series
    for other in current.series.exclude(pk=placeholder.pk):
        makeInstance(other, tech_user)
    responses = []

    with caplog.at_level(logging.DEBUG):
        responses.append(tech.get(studyUrl("detail", current.pk)))
        with django_capture_on_commit_callbacks(execute=True):
            up = uploadFile(
                tech, current.pk, makeDicomBytes(patient_id=MRN), name=FILE_NAME
            )
        responses.append(up)
        instance_id = up.json()["data"]["instance_id"]
        series_id = up.json()["data"]["series_id"]
        responses.append(tech.get(seriesUrl(series_id)))
        responses.append(tech.get(seriesUrl(series_id), {"fields": "viewer"}))
        tech.patch(tagUrl(placeholder.pk), {"slot": None}, format="json")
        tech.patch(tagUrl(series_id), {"slot": "stroke"}, format="json")
        tech.get(
            reverse("app_imaging:v1:admin-instance-dicom", kwargs={"pk": instance_id})
        )
        tech.get(
            reverse(
                "app_imaging:v1:admin-instance-thumbnail", kwargs={"pk": instance_id}
            )
        )
        responses.append(tech.post(studyUrl("complete", current.pk), {}, format="json"))
        responses.append(tech.post(studyUrl("reopen", current.pk), {}, format="json"))
        responses.append(radiologist.get(studyUrl("prior-studies", current.pk)))
        responses.append(
            radiologist.put(
                studyUrl("comparison", current.pk),
                {"comparison_study_id": str(prior.pk)},
                format="json",
            )
        )
        tech.delete(
            reverse("app_imaging:v1:admin-instance-detail", kwargs={"pk": instance_id})
        )

    actions = set(AuditLog.objects.values_list("action", flat=True))
    assert {
        "study.view",
        "instance.upload",
        "series.view",
        "series.tag",
        "series.dicom_view",
        "study.complete",
        "study.reopen",
        "study.priors_view",
        "study.comparison_set",
        "instance.delete",
    } <= actions
    needles = [
        PHI_MARKER,
        NAME_MARKER,
        MRN,
        INDICATION,
        FILE_NAME,
        "jane-roe",
        "1971-02-03",
        current.order.accession_number,
        prior.order.accession_number,
    ]
    for row in AuditLog.objects.all():
        blob = f"{row.target_repr} {json.dumps(row.changes)} {row.actor_email} {row.user_agent}"
        for needle in needles:
            assert needle not in blob, (row.action, needle)
    for needle in needles:
        assert needle not in caplog.text, needle
    assert responses[-4].status_code == 200  # complete passed the expected-series rule
    # the overview shows sex and an age band, never the birth date
    overview = responses[0].json()["data"]["patient"]
    assert "birth_date" not in overview and "1971" not in json.dumps(overview)
    assert overview["age_band"] == "Age 54"
    # minimum necessary: only the study overview (and what returns it) carries the patient
    # (import, list, manifest; the overview, complete and reopen carry it by design)
    # the import answers only the accession it matched (documented `accession` field;
    # the staff client just sent it in the file): nothing else of the patient
    imported = responses[1].json()
    assert imported["data"].pop("accession") == current.order.accession_number
    bodies = [("import", json.dumps(imported))] + [
        (resp.request["PATH_INFO"], resp.content.decode())
        for resp in (responses[2], responses[3])
    ]
    for path, text in bodies:
        for needle in needles:
            assert needle not in text, (path, needle)


@pytest.mark.django_db
def test_error_bodies_leak_nothing():
    user, tech = makeStaff("Technologist")
    _, outsider = makeStaff("Admin")  # holds no image permission: 403
    patient = makePatient(user, mrn=MRN, first_name=PHI_MARKER, last_name=NAME_MARKER)
    study = makeStudy(patient, user)
    makeOrder(patient, user)  # an order without a study must stay invisible too
    errors = [
        tech.get(studyUrl("detail", uuid.uuid4())),
        outsider.get(studyUrl("detail", study.pk)),
        tech.post(
            studyUrl("complete", study.pk), {}, format="json"
        ),  # nothing_to_complete
        tech.post(studyUrl("complete", study.pk), {"version": "x"}, format="json"),
        uploadFile(tech, study.pk, b"junk", name=f"{NAME_MARKER}.dcm"),
        tech.get(seriesUrl(uuid.uuid4())),
    ]

    for resp in errors:
        text = resp.content.decode()
        assert resp.status_code in (403, 404, 422), (resp.status_code, text)
        for needle in (MRN, PHI_MARKER, NAME_MARKER, study.order.accession_number):
            assert needle not in text
        assert (
            "Traceback" not in text and "/backend/" not in text and 'File "' not in text
        )


@pytest.mark.django_db
def test_urls_carry_uuids_only():
    from app_imaging.v1_api.urls import urlpatterns

    for pattern in urlpatterns:
        text = str(pattern.pattern)
        assert "mrn" not in text and "accession" not in text and "name" not in text
        if "<" in text:  # import and the unmatched list take no path parameter
            assert "<uuid:pk>" in text and text.count("<") == 1, text


@pytest.mark.django_db
def test_failed_calls_write_no_success_audit_rows():
    user, tech = makeStaff("Technologist")
    patient = makePatient(user)
    study = makeStudy(patient, user)

    tech.post(studyUrl("complete", study.pk), {}, format="json")  # 422: no ready image
    tech.get(studyUrl("detail", uuid.uuid4()))  # 404
    uploadFile(tech, study.pk, b"junk")  # 422

    assert not AuditLog.objects.filter(
        action__in=[
            audit_actions.STUDY_COMPLETE,
            audit_actions.STUDY_VIEW,
            audit_actions.INSTANCE_UPLOAD,
        ]
    ).exists()
