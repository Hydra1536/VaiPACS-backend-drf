"""Study per order (series come from uploads), the backfill migration, storage keys,
small utils."""

import importlib
import io
from datetime import date

import pytest
from django.apps import apps as django_apps
from django.urls import reverse

from app_imaging.enums import SERIES_SLOT_LABELS, SeriesSlotEnum
from app_imaging.models import Study
from app_imaging.test_utils import (
    makeDicomBytes,
    makeFakeDicomBytes,
    makeInstance,
    makeSeries,
    makeStudy,
)
from app_imaging.utils import (
    createStudyForOrder,
    findPriorStudies,
    getStorageKey,
    getStudyWriteErrorCode,
    hasDicomMagic,
)
from app_ris.enums import OrderStatusEnum
from app_ris.test_utils import makeOrder, makePatient
from app_ris.utils import createOrder

backfill = importlib.import_module("app_imaging.migrations.0002_backfill_studies")
SLOTS = SeriesSlotEnum.getValues()


def assertEmptyStudyWithUid(study):
    assert not study.series.exists()
    assert study.study_instance_uid and len(study.study_instance_uid) <= 64


@pytest.mark.django_db
class TestStudyAutoCreate:
    # BT2.1
    def test_create_order_service_creates_study_with_uid_and_no_series(
        self, tech, patient
    ):
        order = createOrder(
            patient=patient,
            priority="routine",
            clinical_indication="Synthetic",
            referring_physician="Dr. Test",
            created_by=tech[0],
        )

        assert Study.objects.filter(order=order).count() == 1
        assertEmptyStudyWithUid(order.study)
        assert order.study.completed_at is None and order.study.locked_at is None

    # BT2.2
    def test_create_order_endpoint_creates_study(self, desk, patient):
        _, client = desk

        resp = client.post(
            reverse("app_ris:v1:admin-order-create"),
            {
                "patient_id": str(patient.pk),
                "priority": "routine",
                "clinical_indication": "Synthetic",
                "referring_physician": "Dr. Test",
            },
            format="json",
        )

        assert resp.status_code == 201, resp.content
        study = Study.objects.get(order_id=resp.json()["data"]["id"])
        assertEmptyStudyWithUid(study)

    # BT2.3
    def test_series_labels_are_fixed(self):
        assert SLOTS == [
            "stroke",
            "contrast",
            "hemorrhage",
            "comparison",
            "edema",
            "vessels",
        ]
        assert [SERIES_SLOT_LABELS[slot] for slot in SLOTS] == [
            "AX DWI and ADC",
            "AX/SAG/COR 3D C / CUBE",
            "AX SWAN",
            "AX T1 basic",
            "AX T2 Flair",
            "AX T2",
        ]

    # BT2.4
    def test_create_study_for_order_is_idempotent(self, tech, patient):
        order = makeOrder(patient, tech[0])
        study = createStudyForOrder(order)

        again = createStudyForOrder(order)

        assert again.pk == study.pk and Study.objects.count() == 1
        assert again.study_instance_uid == study.study_instance_uid
        assertEmptyStudyWithUid(again)

    # BT2.5
    def test_one_study_per_order_one_series_per_uid_and_per_tag(self, tech, patient):
        from django.db import IntegrityError, transaction

        study = makeStudy(patient, tech[0])
        stroke = study.series.get(slot="stroke")

        with pytest.raises(IntegrityError), transaction.atomic():
            Study.objects.create(order=study.order)
        with pytest.raises(IntegrityError), transaction.atomic():
            makeSeries(study, slot="stroke")
        with pytest.raises(IntegrityError), transaction.atomic():
            makeSeries(study, series_instance_uid=stroke.series_instance_uid)
        makeSeries(study)  # untagged series: any number
        makeSeries(study)
        assert study.series.filter(slot__isnull=True).count() == 2


@pytest.mark.django_db
class TestBackfill:
    # BT2.7
    def test_backfill_reverse_removes_only_empty_studies(self, tech, patient):
        empty = makeStudy(patient, tech[0])
        kept = makeStudy(patient, tech[0])
        makeInstance(kept.series.get(slot="stroke"), tech[0])
        linked_prior = makeStudy(patient, tech[0])
        linker = makeStudy(patient, tech[0])
        Study.objects.filter(pk=linker.pk).update(comparison_study=linked_prior)

        backfill.removeEmptyStudies(django_apps, None)

        remaining = set(Study.objects.values_list("pk", flat=True))
        assert empty.pk not in remaining
        assert {kept.pk, linked_prior.pk, linker.pk} <= remaining


class TestStorageKeyAndMagic:
    # BT2.8
    def test_storage_key_has_uuids_only(self, tech, patient, db):
        study = makeStudy(patient, tech[0])
        series = study.series.get(slot="hemorrhage")

        key = getStorageKey(series, "11111111-1111-1111-1111-111111111111", "dcm")

        assert (
            key
            == f"studies/{study.pk}/{series.pk}/11111111-1111-1111-1111-111111111111.dcm"
        )
        assert series.series_instance_uid not in key
        assert patient.mrn not in key and patient.last_name not in key
        assert study.order.accession_number not in key

    # BT2.9
    @pytest.mark.parametrize(
        "content, expected",
        [
            (makeFakeDicomBytes(), True),
            (b"\0" * 127 + b"DICM", False),  # magic one byte early
            (b"\0" * 129 + b"DICM", False),  # one byte late
            (b"\0" * 128 + b"DICN", False),
            (b"", False),
            (b"DICM", False),
        ],
        ids=["valid", "early", "late", "wrong_magic", "empty", "magic_at_zero"],
    )
    def test_has_dicom_magic(self, content, expected):
        assert hasDicomMagic(io.BytesIO(content)) is expected

    # BT2.10
    def test_has_dicom_magic_rewinds_the_stream(self):
        stream = io.BytesIO(makeFakeDicomBytes())

        hasDicomMagic(stream)

        assert stream.tell() == 0


@pytest.mark.django_db
class TestWriteErrorCode:
    # BT2.11
    def test_cancelled_wins_over_locked(self, tech, patient):
        from django.utils import timezone

        study = makeStudy(patient, tech[0], status=OrderStatusEnum.CANCELLED.value)
        study.locked_at = timezone.now()

        assert getStudyWriteErrorCode(study, study.order) == "order_cancelled"

    # BT2.12
    def test_open_study_has_no_error(self, tech, patient):
        study = makeStudy(patient, tech[0])

        assert getStudyWriteErrorCode(study, study.order) is None


@pytest.mark.django_db
class TestFindPriors:
    # BT2.13
    def test_same_patient_earlier_ready_not_cancelled_newest_first(self, tech):
        user = tech[0]
        patient, other = makePatient(user), makePatient(user)
        current = makeStudy(patient, user, day=date(2026, 3, 10))
        old = makeStudy(patient, user, day=date(2026, 1, 1))
        newer = makeStudy(patient, user, day=date(2026, 2, 1))
        makeStudy(patient, user, day=date(2026, 2, 15))  # no images: not a candidate
        cancelled = makeStudy(
            patient, user, day=date(2026, 2, 20), status=OrderStatusEnum.CANCELLED.value
        )
        later = makeStudy(patient, user, day=date(2026, 4, 1))
        foreign = makeStudy(other, user, day=date(2026, 2, 2))
        processing_only = makeStudy(patient, user, day=date(2026, 2, 3))
        for study in (old, newer, cancelled, later, foreign):
            makeInstance(study.series.get(slot="stroke"), user)
        makeInstance(
            processing_only.series.get(slot="stroke"), user, status="processing"
        )

        result = list(findPriorStudies(current))

        assert [s.pk for s in result] == [newer.pk, old.pk]
        assert result[0].ready_count == 1


class TestSetupHelpersArePhiFree:
    # BT2.14
    def test_models_str_is_the_uuid(self, tech, patient, db):
        study = makeStudy(patient, tech[0])
        instance = makeInstance(study.series.get(slot="stroke"), tech[0])

        for obj in (study, study.series.first(), instance):
            assert str(obj) == str(obj.pk)

    # BT2.15
    def test_dicom_helper_contract(self):
        assert hasDicomMagic(io.BytesIO(makeDicomBytes()))
        assert not hasDicomMagic(io.BytesIO(b"plain text file"))
