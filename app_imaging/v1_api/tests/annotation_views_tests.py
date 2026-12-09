"""Annotations on an image: list, draw, edit (author only, versioned), soft delete."""

import json
import uuid
from datetime import timedelta
from decimal import Decimal

import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone

from app_audit import actions as audit_actions
from app_audit.models import AuditCategory, AuditLog, AuditStatus
from app_audit.test_utils import assertAudited, assertNoSecretInAudit, assertNotAudited
from app_imaging.enums import ANNOTATION_COLORS
from app_imaging.models import Annotation, Instance, Study
from app_imaging.test_utils import getSeries, makeInstance, makeStudy
from app_ris.models import Order
from app_ris.test_utils import makeStaff
from utils_common.test_utils import (
    assertError,
    assertPaginated,
    assertSuccess,
    assertValidationError,
)

ANNOTATION_KEYS = {
    "id",
    "kind",
    "frame",
    "geometry",
    "label",
    "measurement_mm",
    "color",
    "version",
    "author_name",
    "is_mine",
    "created_at",
    "updated_at",
}
LABEL_MARKER = "ZZ-LABEL-7731"
# the test image is 8 x 8 px
GEOMETRIES = {
    "arrow": {"from": [1, 1], "to": [6, 6]},
    "line": {"from": [0, 0], "to": [3, 4]},
    "circle": {"center": [4, 4], "radius": 2},
    "rect": {"x": 1, "y": 1, "w": 4, "h": 3},
    "polygon": {"points": [[1, 1], [6, 1], [3, 6]]},
    "freehand": {"points": [[1, 1], [2, 2], [3, 1]]},
}
KINDS = sorted(GEOMETRIES)


def listUrl(instance_id):
    return reverse(
        "app_imaging:v1:admin-instance-annotations", kwargs={"pk": instance_id}
    )


def detailUrl(pk):
    return reverse("app_imaging:v1:admin-annotation-detail", kwargs={"pk": pk})


def body(kind="arrow", **overrides):
    data = {"kind": kind, "geometry": GEOMETRIES[kind]}
    data.update(overrides)
    return data


def post(client, instance_id, data):
    return client.post(listUrl(instance_id), data, format="json")


def patch(client, pk, data):
    return client.patch(detailUrl(pk), data, format="json")


def makeAnnotation(instance, author, kind="arrow", **overrides):
    fields = {
        "instance": instance,
        "author": author,
        "kind": kind,
        "geometry": GEOMETRIES[kind],
        "color": ANNOTATION_COLORS[0],
    }
    fields.update(overrides)
    return Annotation.objects.create(**fields)


@pytest.fixture
def study(tech, patient):
    return makeStudy(patient, tech[0])


@pytest.fixture
def instance(tech, study):
    return makeInstance(getSeries(study), tech[0])


@pytest.fixture
def other_radiologist(db):
    return makeStaff("Radiologist")


@pytest.mark.django_db
class TestDrawAnnotation:
    # BT4.1
    @pytest.mark.parametrize("kind", KINDS)
    def test_draw_each_kind(self, radiologist, instance, kind):
        user, client = radiologist

        resp = post(client, instance.pk, body(kind, label="Lesion", color="#00E5FF"))

        data = assertSuccess(resp, 201)
        assert set(data) == ANNOTATION_KEYS
        assert data["kind"] == kind and data["geometry"] == GEOMETRIES[kind]
        assert data["label"] == "Lesion" and data["color"] == "#00E5FF"
        assert data["version"] == 1 and data["is_mine"] is True
        assert data["author_name"] == "Staff Member"
        row = Annotation.objects.get(pk=data["id"])
        assert row.instance == instance and row.author == user
        assert row.deleted_at is None and row.version == 1
        audit = assertAudited(
            audit_actions.ANNOTATION_CREATE,
            actor=user,
            target=row,
            changes={"kind": kind, "has_label": True},
        )
        assert audit.category == "write"

    # BT4.2
    def test_draw_defaults_color_and_empty_label(self, radiologist, instance):
        _, client = radiologist

        data = assertSuccess(post(client, instance.pk, body()), 201)

        assert data["color"] == ANNOTATION_COLORS[0] and data["label"] is None
        assert data["measurement_mm"] is None
        assertAudited(
            audit_actions.ANNOTATION_CREATE,
            changes={"kind": "arrow", "has_label": False},
        )

    # BT4.3
    @pytest.mark.parametrize("color", ANNOTATION_COLORS)
    def test_every_palette_color_is_accepted(self, radiologist, instance, color):
        _, client = radiologist

        data = assertSuccess(post(client, instance.pk, body(color=color)), 201)

        assert data["color"] == color

    # BT4.4
    @pytest.mark.parametrize(
        "color", ["#FFFFFF", "#ffd60a", "red", "", "#FFD60A ", "#FFD60", None, 5]
    )
    def test_color_outside_the_palette_is_422(self, radiologist, instance, color):
        _, client = radiologist

        resp = post(client, instance.pk, body(color=color))

        assertValidationError(resp, "color")
        assert not Annotation.objects.exists()

    # BT4.5
    @pytest.mark.parametrize("length,ok", [(1, True), (120, True), (121, False)])
    def test_label_length_boundary(self, radiologist, instance, length, ok):
        _, client = radiologist

        resp = post(client, instance.pk, body(label="L" * length))

        if ok:
            assert assertSuccess(resp, 201)["label"] == "L" * length
        else:
            assertValidationError(resp, "label")
            assert not Annotation.objects.exists()

    # BT4.6
    @pytest.mark.parametrize("label", ["", "   ", None])
    def test_blank_label_is_stored_as_null(self, radiologist, instance, label):
        _, client = radiologist

        data = assertSuccess(post(client, instance.pk, body(label=label)), 201)

        assert data["label"] is None
        assert Annotation.objects.get().label is None

    # BT4.7
    @pytest.mark.parametrize(
        "label",
        [
            "<script>alert(1)</script>",
            '"><img src=x onerror=alert(1)>',
            "javascript:alert(1)",
            "{{7*7}} ${7*7}",
            "'; DROP TABLE app_imaging_annotation;--",
            "<b>bold</b> & more",
        ],
    )
    def test_html_and_script_label_is_stored_and_returned_as_inert_text(
        self, radiologist, instance, label
    ):
        _, client = radiologist

        resp = post(client, instance.pk, body(label=label))

        assert resp["Content-Type"].startswith("application/json")
        assert assertSuccess(resp, 201)["label"] == label
        assert Annotation.objects.get().label == label
        listed = assertPaginated(client.get(listUrl(instance.pk)))
        assert listed[0]["label"] == label

    # BT4.8
    def test_unicode_label_round_trips(self, radiologist, instance):
        _, client = radiologist
        label = "左肺結節 ✓ émoji 😀 ‮rtl"

        data = assertSuccess(post(client, instance.pk, body(label=label)), 201)

        assert data["label"] == label

    # BT4.9
    @pytest.mark.parametrize("kind", [None, "", "star", "ARROW", 3, ["arrow"]])
    def test_bad_kind_is_422(self, radiologist, instance, kind):
        _, client = radiologist

        resp = post(
            client, instance.pk, {"kind": kind, "geometry": GEOMETRIES["arrow"]}
        )

        assertValidationError(resp, "kind")

    # BT4.10
    def test_missing_fields_are_422(self, radiologist, instance):
        _, client = radiologist

        assertValidationError(post(client, instance.pk, {}), "kind", "geometry")
        assertValidationError(post(client, instance.pk, {"kind": "arrow"}), "geometry")
        assertValidationError(
            post(client, instance.pk, {"kind": "arrow", "geometry": None}), "geometry"
        )

    # BT4.11
    @pytest.mark.parametrize(
        "kind,geometry",
        [
            ("arrow", {"from": [9, 1], "to": [1, 1]}),
            ("arrow", {"from": [-1, 1], "to": [1, 1]}),
            ("arrow", {"from": [1, 1]}),
            ("arrow", {"from": [True, False], "to": [1, 1]}),
            ("arrow", {"from": ["1", "1"], "to": [1, 1]}),
            ("arrow", [[1, 1], [2, 2]]),
            ("arrow", "from 1,1 to 2,2"),
            ("line", {"from": [0, 0], "to": [1, 99]}),
            ("circle", {"center": [4, 4], "radius": 0}),
            ("circle", {"center": [4, 4], "radius": -2}),
            ("circle", {"center": [4, 4], "radius": "2"}),
            ("rect", {"x": 1, "y": 1, "w": 0, "h": 3}),
            ("rect", {"x": 1, "y": 1, "w": 4, "h": -3}),
            ("rect", {"x": 6, "y": 1, "w": 4, "h": 3}),
            ("polygon", {"points": [[1, 1], [2, 2]]}),
            ("polygon", {"points": [[1, 1]] * 201}),
            ("polygon", {"points": [[1, 1], [2, 2], [9, 9]]}),
            ("freehand", {"points": [[1, 1]]}),
            ("freehand", {"points": [[1, 1]] * 2001}),
            ("freehand", {"from": [1, 1], "to": [2, 2]}),
        ],
    )
    def test_invalid_geometry_is_422_and_nothing_saved(
        self, radiologist, instance, kind, geometry
    ):
        _, client = radiologist

        resp = post(client, instance.pk, {"kind": kind, "geometry": geometry})

        assertValidationError(resp, "geometry")
        assert not Annotation.objects.exists()
        assertNotAudited(audit_actions.ANNOTATION_CREATE)

    # BT4.12
    def test_geometry_over_64_kb_is_422(self, radiologist, instance):
        _, client = radiologist
        geometry = {"from": [1, 1], "to": [2, 2], "pad": "x" * 70_000}

        resp = post(client, instance.pk, {"kind": "arrow", "geometry": geometry})

        errors = assertValidationError(resp, "geometry")
        assert "64 KB" in errors["geometry"][0]
        assert not Annotation.objects.exists()

    # BT4.13
    @pytest.mark.parametrize("literal", ["NaN", "Infinity", "-Infinity"])
    def test_nan_and_infinity_literals_are_rejected_not_a_500(
        self, radiologist, instance, literal
    ):
        _, client = radiologist
        raw = f'{{"kind":"arrow","geometry":{{"from":[{literal},1],"to":[2,2]}}}}'

        resp = client.post(listUrl(instance.pk), raw, content_type="application/json")

        assert resp.status_code in (400, 422)
        assert not Annotation.objects.exists()

    # BT4.14
    def test_overflowing_float_coordinate_is_422(self, radiologist, instance):
        _, client = radiologist
        raw = '{"kind":"arrow","geometry":{"from":[1e999,1],"to":[2,2]}}'

        resp = client.post(listUrl(instance.pk), raw, content_type="application/json")

        assertValidationError(resp, "geometry")
        assert not Annotation.objects.exists()

    # BT4.15
    @pytest.mark.parametrize("kind", ["arrow", "line", "circle", "rect", "polygon"])
    def test_unknown_image_size_is_422(self, radiologist, study, kind):
        _, client = radiologist
        unsized = makeInstance(
            getSeries(study, "stroke"),
            radiologist[0],
            rows=None,
            columns=None,
            sort_key=2,
        )

        resp = post(client, unsized.pk, body(kind))

        assertValidationError(resp, "geometry")

    # BT4.16
    def test_points_exactly_on_the_image_edge_are_accepted(self, radiologist, instance):
        _, client = radiologist
        geometry = {"from": [0, 0], "to": [8, 8]}

        resp = post(client, instance.pk, {"kind": "arrow", "geometry": geometry})

        assertSuccess(resp, 201)

    # BT4.17
    def test_mass_assignment_is_ignored(self, radiologist, other_radiologist, instance):
        user, client = radiologist
        forged_id = str(uuid.uuid4())

        resp = post(
            client,
            instance.pk,
            body(
                id=forged_id,
                author=other_radiologist[0].pk,
                author_id=other_radiologist[0].pk,
                instance=str(uuid.uuid4()),
                version=99,
                deleted_at="2020-01-01T00:00:00Z",
                measurement_mm="999.99",
                created_at="2000-01-01T00:00:00Z",
            ),
        )

        data = assertSuccess(resp, 201)
        row = Annotation.objects.get()
        assert str(row.pk) != forged_id and data["version"] == 1
        assert row.author == user and row.instance == instance
        assert row.deleted_at is None and row.measurement_mm is None
        assert row.created_at.year != 2000

    # BT4.18
    def test_draw_on_a_locked_and_signed_study_still_works(
        self, radiologist, study, instance
    ):
        _, client = radiologist
        Study.objects.filter(pk=study.pk).update(
            locked_at=timezone.now(), completed_at=timezone.now()
        )
        Order.objects.filter(pk=study.order_id).update(status="reported")
        row = makeAnnotation(instance, radiologist[0])

        assertSuccess(post(client, instance.pk, body("circle")), 201)
        assertSuccess(patch(client, row.pk, {"label": "late note", "version": 1}))
        assert client.delete(detailUrl(row.pk)).status_code == 204

    # BT4.19
    def test_audit_never_holds_the_label_text(self, radiologist, instance):
        _, client = radiologist

        created = assertSuccess(
            post(client, instance.pk, body(label=LABEL_MARKER)), 201
        )
        patch(client, created["id"], {"label": LABEL_MARKER + "-v2", "version": 1})
        client.delete(detailUrl(created["id"]))

        assert AuditLog.objects.count() == 3
        assertNoSecretInAudit(LABEL_MARKER)
        assert LABEL_MARKER not in json.dumps(
            list(AuditLog.objects.values_list("changes", flat=True))
        )

    # BT4.20
    def test_create_is_not_idempotent_two_posts_two_rows(self, radiologist, instance):
        _, client = radiologist

        post(client, instance.pk, body())
        post(client, instance.pk, body())

        assert Annotation.objects.count() == 2


@pytest.mark.django_db
class TestRulerMeasurement:
    @pytest.fixture
    def spaced(self, study, tech):
        return makeInstance(
            getSeries(study, "stroke"),
            tech[0],
            pixel_spacing_row_mm=Decimal("0.5"),
            pixel_spacing_col_mm=Decimal("0.5"),
        )

    # BT4.21
    def test_line_gets_measurement_from_pixel_spacing(self, radiologist, spaced):
        _, client = radiologist

        data = assertSuccess(post(client, spaced.pk, body("line")), 201)

        # 3-4-5 triangle: 5 px * 0.5 mm
        assert Decimal(data["measurement_mm"]) == Decimal("2.50")
        assert Annotation.objects.get().measurement_mm == Decimal("2.50")

    # BT4.22
    def test_line_without_pixel_spacing_has_null_measurement(
        self, radiologist, instance
    ):
        _, client = radiologist

        data = assertSuccess(post(client, instance.pk, body("line")), 201)

        assert data["measurement_mm"] is None

    # BT4.23
    def test_client_measurement_is_ignored(self, radiologist, spaced, instance):
        _, client = radiologist

        with_spacing = post(client, spaced.pk, body("line", measurement_mm="9999.00"))
        without = post(client, instance.pk, body("line", measurement_mm="9999.00"))

        assert Decimal(assertSuccess(with_spacing, 201)["measurement_mm"]) == Decimal(
            "2.50"
        )
        assert assertSuccess(without, 201)["measurement_mm"] is None

    # BT4.24
    @pytest.mark.parametrize("kind", [k for k in KINDS if k != "line"])
    def test_other_kinds_never_get_a_measurement(self, radiologist, spaced, kind):
        _, client = radiologist

        data = assertSuccess(
            post(client, spaced.pk, body(kind, measurement_mm="5")), 201
        )

        assert data["measurement_mm"] is None

    # BT4.25
    def test_editing_a_line_recomputes_the_measurement(self, radiologist, spaced):
        _, client = radiologist
        created = assertSuccess(post(client, spaced.pk, body("line")), 201)

        resp = patch(
            client,
            created["id"],
            {"geometry": {"from": [0, 0], "to": [6, 8]}, "version": 1},
        )

        data = assertSuccess(resp)
        assert (
            Decimal(data["measurement_mm"]) == Decimal("5.00") and data["version"] == 2
        )
        row = assertAudited(audit_actions.ANNOTATION_UPDATE, actor=radiologist[0])
        assert row.changes == {
            "geometry": "(changed)",
            "measurement_mm": ["2.50", "5.00"],
        }

    # BT4.26
    def test_patch_cannot_set_the_measurement(self, radiologist, spaced):
        _, client = radiologist
        created = assertSuccess(post(client, spaced.pk, body("line")), 201)

        resp = patch(client, created["id"], {"measurement_mm": "777", "version": 1})

        data = assertSuccess(resp)
        assert (
            Decimal(data["measurement_mm"]) == Decimal("2.50") and data["version"] == 1
        )


@pytest.mark.django_db
class TestListAnnotations:
    # BT4.27
    def test_list_shape_order_and_is_mine(
        self, radiologist, other_radiologist, instance
    ):
        user, client = radiologist
        base = timezone.now()
        first = makeAnnotation(instance, other_radiologist[0], label="first")
        second = makeAnnotation(instance, user, "circle", label="second")
        Annotation.objects.filter(pk=first.pk).update(
            created_at=base - timedelta(hours=2)
        )
        Annotation.objects.filter(pk=second.pk).update(
            created_at=base - timedelta(hours=1)
        )

        rows = assertPaginated(client.get(listUrl(instance.pk)))

        assert [r["id"] for r in rows] == [
            str(first.pk),
            str(second.pk),
        ]  # oldest first
        assert all(set(r) == ANNOTATION_KEYS for r in rows)
        assert [r["is_mine"] for r in rows] == [False, True]
        assert rows[0]["author_name"] == "Staff Member"

    # BT4.28
    def test_empty_list(self, radiologist, instance):
        assert assertPaginated(radiologist[1].get(listUrl(instance.pk))) == []

    # BT4.29
    def test_list_has_no_author_email_or_id(self, radiologist, instance):
        makeAnnotation(instance, radiologist[0])

        text = radiologist[1].get(listUrl(instance.pk)).content.decode()

        assert radiologist[0].email not in text and "author_id" not in text

    # BT4.30
    def test_other_images_annotations_never_appear(self, radiologist, study, instance):
        user, client = radiologist
        elsewhere = makeInstance(getSeries(study, "stroke"), user, sort_key=2)
        mine = makeAnnotation(instance, user)
        makeAnnotation(elsewhere, user, "circle")

        rows = assertPaginated(client.get(listUrl(instance.pk)))

        assert [r["id"] for r in rows] == [str(mine.pk)]

    # BT4.31
    def test_soft_deleted_annotation_is_hidden(self, radiologist, instance):
        user, client = radiologist
        gone = makeAnnotation(instance, user)
        live = makeAnnotation(instance, user, "circle")
        Annotation.objects.filter(pk=gone.pk).update(deleted_at=timezone.now())

        rows = assertPaginated(client.get(listUrl(instance.pk)))

        assert [r["id"] for r in rows] == [str(live.pk)]

    # BT4.32
    def test_pagination_default_and_cap(self, radiologist, instance):
        user, client = radiologist
        Annotation.objects.bulk_create(
            [
                Annotation(
                    instance=instance,
                    author=user,
                    kind="arrow",
                    geometry=GEOMETRIES["arrow"],
                    color=ANNOTATION_COLORS[0],
                )
                for _ in range(1001)
            ]
        )

        default = client.get(listUrl(instance.pk)).json()
        small = client.get(listUrl(instance.pk), {"page_size": 3}).json()
        huge = client.get(listUrl(instance.pk), {"page_size": 100000}).json()

        assert default["count"] == 1001 and len(default["results"]) == 200
        assert default["next"] is not None
        assert len(small["results"]) == 3
        assert len(huge["results"]) == 1000  # max_page_size

    # BT4.33
    def test_list_query_count_does_not_grow(
        self, radiologist, other_radiologist, instance
    ):
        user, client = radiologist

        def countQueries():
            with CaptureQueriesContext(connection) as queries:
                assertPaginated(client.get(listUrl(instance.pk)))
            return len(queries)

        makeAnnotation(instance, user)
        countQueries()  # warm-up: content types and permission caches
        few = countQueries()
        for author in (user, other_radiologist[0]) * 10:
            makeAnnotation(instance, author, "circle")

        assert countQueries() == few

    # BT4.34
    @pytest.mark.parametrize("with_annotation", [True, False])
    def test_listing_is_audited_without_label_text(
        self, radiologist, instance, with_annotation
    ):
        user, client = radiologist
        if with_annotation:
            makeAnnotation(instance, user, label=LABEL_MARKER)

        assertPaginated(client.get(listUrl(instance.pk)))

        audit = assertAudited(
            audit_actions.ANNOTATION_VIEW, actor=user, target=instance, changes=None
        )
        assert audit.category == AuditCategory.READ
        assert audit.target_repr == str(instance.pk)
        if with_annotation:
            assertNoSecretInAudit(LABEL_MARKER)


@pytest.mark.django_db
class TestAnnotationAuth:
    # BT4.35
    def test_anonymous_is_401_everywhere(self, api_client, radiologist, instance):
        row = makeAnnotation(instance, radiologist[0])

        assert api_client.get(listUrl(instance.pk)).status_code == 401
        assert (
            api_client.post(listUrl(instance.pk), body(), format="json").status_code
            == 401
        )
        assert (
            api_client.patch(
                detailUrl(row.pk), {"version": 1}, format="json"
            ).status_code
            == 401
        )
        assert api_client.delete(detailUrl(row.pk)).status_code == 401
        assert Annotation.objects.count() == 1 and row.version == 1

    # BT4.36
    @pytest.mark.parametrize("role", ["Front desk", "Admin", None])
    def test_roles_without_annotation_permissions_get_403(
        self, radiologist, instance, role
    ):
        row = makeAnnotation(instance, radiologist[0])
        _, client = makeStaff(role)

        assertError(client.get(listUrl(instance.pk)), 403, "permission_denied")
        assertError(post(client, instance.pk, body()), 403, "permission_denied")
        assertError(
            patch(client, row.pk, {"label": "x", "version": 1}),
            403,
            "permission_denied",
        )
        assertError(client.delete(detailUrl(row.pk)), 403, "permission_denied")
        row.refresh_from_db()
        assert row.label is None and row.deleted_at is None

    # BT4.37
    def test_technologist_can_read_but_not_draw_edit_or_delete(
        self, tech, radiologist, instance
    ):
        row = makeAnnotation(instance, radiologist[0], label="note")
        _, client = tech

        rows = assertPaginated(client.get(listUrl(instance.pk)))
        assert [r["id"] for r in rows] == [str(row.pk)] and rows[0]["is_mine"] is False
        assertError(post(client, instance.pk, body()), 403, "permission_denied")
        assertError(
            patch(client, row.pk, {"label": "x", "version": 1}),
            403,
            "permission_denied",
        )
        assertError(client.delete(detailUrl(row.pk)), 403, "permission_denied")
        assert Annotation.objects.count() == 1
        row.refresh_from_db()
        assert row.label == "note" and row.deleted_at is None

    # BT4.38
    def test_user_without_staff_type_is_403(
        self, create_user_and_client_for_test_case, instance
    ):
        _, client, _ = create_user_and_client_for_test_case()

        assertError(client.get(listUrl(instance.pk)), 403, "permission_denied")

    # BT4.39
    @pytest.mark.parametrize("method", ["put", "post", "get"])
    def test_wrong_methods_are_405(self, radiologist, instance, method):
        _, client = radiologist
        row = makeAnnotation(instance, radiologist[0])

        resp = getattr(client, method)(detailUrl(row.pk), {}, format="json")

        assert resp.status_code == 405

    # BT4.40
    def test_collection_url_rejects_patch_and_delete(self, radiologist, instance):
        _, client = radiologist

        assert client.patch(listUrl(instance.pk), {}, format="json").status_code == 405
        assert client.delete(listUrl(instance.pk)).status_code == 405


@pytest.mark.django_db
class TestImageLookup:
    # BT4.41
    def test_unknown_image_is_404(self, radiologist):
        _, client = radiologist
        unknown = uuid.uuid4()

        assertError(client.get(listUrl(unknown)), 404, "not_found")
        assertError(post(client, unknown, body()), 404, "not_found")

    # BT4.42
    def test_non_uuid_path_is_404(self, radiologist):
        _, client = radiologist

        url = listUrl(uuid.uuid4()).rsplit("/", 2)[0] + "/abc/annotations"

        assert client.get(url).status_code == 404

    # BT4.43
    def test_deleted_image_is_404_and_hides_its_annotations(
        self, radiologist, instance
    ):
        user, client = radiologist
        row = makeAnnotation(instance, user)
        Instance.objects.filter(pk=instance.pk).update(deleted_at=timezone.now())

        assertError(client.get(listUrl(instance.pk)), 404, "not_found")
        assertError(post(client, instance.pk, body()), 404, "not_found")
        assertError(
            patch(client, row.pk, {"label": "x", "version": 1}), 404, "not_found"
        )
        assertError(client.delete(detailUrl(row.pk)), 404, "not_found")
        assert Annotation.objects.filter(pk=row.pk, deleted_at__isnull=True).exists()

    # BT4.44
    @pytest.mark.parametrize("status", ["processing", "rejected"])
    def test_image_that_is_not_ready_is_404(self, radiologist, study, status):
        user, client = radiologist
        pending = makeInstance(getSeries(study), user, status=status, sort_key=3)

        assertError(client.get(listUrl(pending.pk)), 404, "not_found")
        assertError(post(client, pending.pk, body()), 404, "not_found")
        assert not Annotation.objects.exists()

    # BT4.45
    def test_annotation_id_used_as_image_id_is_404(self, radiologist, instance):
        user, client = radiologist
        row = makeAnnotation(instance, user)

        assertError(client.get(listUrl(row.pk)), 404, "not_found")

    # BT4.46
    def test_image_id_used_as_annotation_id_is_404(self, radiologist, instance):
        _, client = radiologist

        assertError(
            patch(client, instance.pk, {"label": "x", "version": 1}), 404, "not_found"
        )
        assertError(client.delete(detailUrl(instance.pk)), 404, "not_found")

    # BT4.47
    def test_unknown_annotation_is_404_without_audit(self, radiologist):
        _, client = radiologist
        unknown = uuid.uuid4()

        assertError(
            patch(client, unknown, {"label": "x", "version": 1}), 404, "not_found"
        )
        assertError(client.delete(detailUrl(unknown)), 404, "not_found")
        assert not AuditLog.objects.exists()


@pytest.mark.django_db
class TestEditAnnotation:
    @pytest.fixture
    def row(self, radiologist, instance):
        return makeAnnotation(instance, radiologist[0], label="before")

    # BT4.48
    def test_edit_geometry_label_and_color(self, radiologist, row):
        user, client = radiologist
        new_geometry = {"from": [2, 2], "to": [5, 5]}

        resp = patch(
            client,
            row.pk,
            {
                "geometry": new_geometry,
                "label": "after",
                "color": ANNOTATION_COLORS[3],
                "version": 1,
            },
        )

        data = assertSuccess(resp)
        assert set(data) == ANNOTATION_KEYS and data["version"] == 2
        row.refresh_from_db()
        assert row.geometry == new_geometry and row.label == "after"
        assert row.color == ANNOTATION_COLORS[3] and row.version == 2
        audit = assertAudited(audit_actions.ANNOTATION_UPDATE, actor=user, target=row)
        assert audit.changes == {
            "geometry": "(changed)",
            "color": [ANNOTATION_COLORS[0], ANNOTATION_COLORS[3]],
            "label_changed": True,
        }

    # BT4.49
    def test_label_only_edit_audits_flag_not_text(self, radiologist, row):
        _, client = radiologist

        assertSuccess(patch(client, row.pk, {"label": LABEL_MARKER, "version": 1}))

        audit = assertAudited(audit_actions.ANNOTATION_UPDATE)
        assert audit.changes == {"label_changed": True}
        assertNoSecretInAudit(LABEL_MARKER, "before")

    # BT4.50
    def test_clearing_the_label(self, radiologist, row):
        _, client = radiologist

        data = assertSuccess(patch(client, row.pk, {"label": None, "version": 1}))

        assert data["label"] is None and data["version"] == 2

    # BT4.51
    def test_no_change_patch_keeps_version_and_writes_no_audit(self, radiologist, row):
        _, client = radiologist

        resp = patch(
            client,
            row.pk,
            {
                "geometry": GEOMETRIES["arrow"],
                "label": "before",
                "color": ANNOTATION_COLORS[0],
                "version": 1,
            },
        )

        assert assertSuccess(resp)["version"] == 1
        row.refresh_from_db()
        assert row.version == 1
        assertNotAudited(audit_actions.ANNOTATION_UPDATE)

    # BT4.52
    def test_version_only_patch_is_a_no_op(self, radiologist, row):
        _, client = radiologist

        assert assertSuccess(patch(client, row.pk, {"version": 1}))["version"] == 1
        assertNotAudited(audit_actions.ANNOTATION_UPDATE)

    # BT4.53
    def test_blank_label_on_a_null_label_is_no_change(self, radiologist, instance):
        user, client = radiologist
        row = makeAnnotation(instance, user)

        assert (
            assertSuccess(patch(client, row.pk, {"label": "  ", "version": 1}))[
                "version"
            ]
            == 1
        )

    # BT4.54
    def test_stale_version_is_409_and_data_unchanged(self, radiologist, row):
        _, client = radiologist
        assertSuccess(patch(client, row.pk, {"label": "v2", "version": 1}))

        resp = patch(client, row.pk, {"label": "stale write", "version": 1})

        assertError(resp, 409, "edit_conflict")
        row.refresh_from_db()
        assert row.label == "v2" and row.version == 2

    # BT4.55
    @pytest.mark.parametrize("version", [2, 99])
    def test_future_version_is_409_too(self, radiologist, row, version):
        resp = patch(radiologist[1], row.pk, {"label": "x", "version": version})

        assertError(resp, 409, "edit_conflict")
        row.refresh_from_db()
        assert row.label == "before"

    # BT4.56
    @pytest.mark.parametrize("version", [None, 0, -1, "abc", 1.5, [1], True])
    def test_bad_version_is_422(self, radiologist, row, version):
        resp = patch(radiologist[1], row.pk, {"label": "x", "version": version})

        assertValidationError(resp, "version")
        row.refresh_from_db()
        assert row.label == "before"

    # BT4.57
    def test_missing_version_is_422(self, radiologist, row):
        assertValidationError(patch(radiologist[1], row.pk, {"label": "x"}), "version")

    # BT4.58
    def test_invalid_label_and_color_on_patch_are_422(self, radiologist, row):
        _, client = radiologist

        assertValidationError(
            patch(client, row.pk, {"label": "L" * 121, "version": 1}), "label"
        )
        assertValidationError(
            patch(client, row.pk, {"color": "#123456", "version": 1}), "color"
        )
        row.refresh_from_db()
        assert row.version == 1

    # BT4.59
    def test_patched_geometry_is_validated_against_the_stored_kind(
        self, radiologist, row
    ):
        _, client = radiologist

        resp = patch(client, row.pk, {"geometry": GEOMETRIES["circle"], "version": 1})

        assertValidationError(resp, "geometry")
        row.refresh_from_db()
        assert row.geometry == GEOMETRIES["arrow"] and row.version == 1

    # BT4.60
    @pytest.mark.parametrize(
        "geometry", [{"from": [9, 1], "to": [1, 1]}, {"from": [1, 1]}, None, [], "x"]
    )
    def test_patched_geometry_out_of_bounds_or_malformed_is_422(
        self, radiologist, row, geometry
    ):
        resp = patch(radiologist[1], row.pk, {"geometry": geometry, "version": 1})

        assertValidationError(resp, "geometry")
        row.refresh_from_db()
        assert row.geometry == GEOMETRIES["arrow"]

    # BT4.61
    def test_kind_is_immutable(self, radiologist, row):
        _, client = radiologist

        resp = patch(client, row.pk, {"kind": "circle", "version": 1})

        data = assertSuccess(resp)
        assert data["kind"] == "arrow" and data["version"] == 1
        row.refresh_from_db()
        assert row.kind == "arrow"

    # BT4.62
    def test_patch_mass_assignment_is_ignored(
        self, radiologist, other_radiologist, row, instance, study, tech
    ):
        _, client = radiologist
        elsewhere = makeInstance(getSeries(study), tech[0], sort_key=5)

        resp = patch(
            client,
            row.pk,
            {
                "label": "kept",
                "version": 1,
                "id": str(uuid.uuid4()),
                "author": other_radiologist[0].pk,
                "instance": str(elsewhere.pk),
                "deleted_at": "2020-01-01T00:00:00Z",
                "created_at": "2000-01-01T00:00:00Z",
            },
        )

        assertSuccess(resp)
        row.refresh_from_db()
        assert row.label == "kept" and row.version == 2
        assert row.author == radiologist[0] and row.instance == instance
        assert row.deleted_at is None and row.created_at.year != 2000

    # BT4.63
    def test_script_label_on_patch_is_stored_as_text(self, radiologist, row):
        label = "<script>alert(1)</script>"

        data = assertSuccess(
            patch(radiologist[1], row.pk, {"label": label, "version": 1})
        )

        assert data["label"] == label

    # BT4.64
    def test_replaying_the_same_patch_conflicts(self, radiologist, row):
        _, client = radiologist
        payload = {"label": "once", "version": 1}

        assertSuccess(patch(client, row.pk, payload))
        replay = patch(client, row.pk, payload)

        assertError(replay, 409, "edit_conflict")
        assert (
            AuditLog.objects.filter(action=audit_actions.ANNOTATION_UPDATE).count() == 1
        )


@pytest.mark.django_db
class TestAuthorOnly:
    @pytest.fixture
    def row(self, radiologist, instance):
        return makeAnnotation(instance, radiologist[0], label="mine")

    # BT4.65
    def test_other_radiologist_cannot_edit_and_failure_is_audited(
        self, other_radiologist, row
    ):
        intruder, client = other_radiologist

        resp = patch(client, row.pk, {"label": "hijack", "version": 1})

        assertError(resp, 403, "not_author")
        row.refresh_from_db()
        assert row.label == "mine" and row.version == 1
        failed = assertAudited(
            audit_actions.ANNOTATION_UPDATE,
            status=AuditStatus.FAILED,
            actor=intruder,
            target=row,
            changes={"reason": "not_author"},
        )
        assert failed.category == "write"

    # BT4.66
    def test_other_radiologist_cannot_delete_and_failure_is_audited(
        self, other_radiologist, row
    ):
        intruder, client = other_radiologist

        resp = client.delete(detailUrl(row.pk))

        assertError(resp, 403, "not_author")
        row.refresh_from_db()
        assert row.deleted_at is None
        assertAudited(
            audit_actions.ANNOTATION_DELETE,
            status=AuditStatus.FAILED,
            actor=intruder,
            target=row,
            changes={"reason": "not_author"},
        )
        assertNotAudited(audit_actions.ANNOTATION_UPDATE)

    # BT4.67
    def test_not_author_wins_over_a_stale_version(self, other_radiologist, row):
        resp = patch(other_radiologist[1], row.pk, {"label": "x", "version": 42})

        assertError(resp, 403, "not_author")

    # BT4.68
    def test_not_author_does_not_validate_geometry_or_leak_it(
        self, other_radiologist, row
    ):
        resp = patch(
            other_radiologist[1], row.pk, {"geometry": {"from": [99, 99]}, "version": 1}
        )

        assertError(resp, 403, "not_author")

    # BT4.69
    def test_readers_see_but_do_not_own(self, other_radiologist, row):
        rows = assertPaginated(other_radiologist[1].get(listUrl(row.instance_id)))

        assert [r["id"] for r in rows] == [str(row.pk)] and rows[0]["is_mine"] is False

    # BT4.70
    def test_failed_attempt_audit_has_no_label_or_geometry(
        self, other_radiologist, row
    ):
        patch(other_radiologist[1], row.pk, {"label": LABEL_MARKER, "version": 1})

        assertNoSecretInAudit(LABEL_MARKER, "mine")


@pytest.mark.django_db
class TestDeleteAnnotation:
    # BT4.71
    def test_soft_delete_hides_it_everywhere(self, radiologist, instance):
        user, client = radiologist
        row = makeAnnotation(instance, user, label=LABEL_MARKER)
        keep = makeAnnotation(instance, user, "circle")

        resp = client.delete(detailUrl(row.pk))

        assert resp.status_code == 204 and resp.content == b""
        row.refresh_from_db()  # the row stays (soft delete)
        assert row.deleted_at is not None
        rows = assertPaginated(client.get(listUrl(instance.pk)))
        assert [r["id"] for r in rows] == [str(keep.pk)]
        audit = assertAudited(audit_actions.ANNOTATION_DELETE, actor=user, target=row)
        assert audit.changes == {"deleted": [False, True]} and audit.category == "write"
        assertNoSecretInAudit(LABEL_MARKER)

    # BT4.72
    def test_second_delete_and_patch_on_a_deleted_annotation_are_404(
        self, radiologist, instance
    ):
        user, client = radiologist
        row = makeAnnotation(instance, user)
        client.delete(detailUrl(row.pk))

        assertError(client.delete(detailUrl(row.pk)), 404, "not_found")
        assertError(
            patch(client, row.pk, {"label": "x", "version": 1}), 404, "not_found"
        )
        assert (
            AuditLog.objects.filter(action=audit_actions.ANNOTATION_DELETE).count() == 1
        )
        assertNotAudited(audit_actions.ANNOTATION_UPDATE)

    # BT4.73
    def test_deleted_annotation_cannot_be_resurrected_by_patch(
        self, radiologist, instance
    ):
        user, client = radiologist
        row = makeAnnotation(instance, user, deleted_at=timezone.now())

        resp = patch(client, row.pk, {"deleted_at": None, "version": 1})

        assertError(resp, 404, "not_found")
        row.refresh_from_db()
        assert row.deleted_at is not None

    # BT4.74
    def test_delete_does_not_touch_other_annotations(self, radiologist, instance):
        user, client = radiologist
        row = makeAnnotation(instance, user)
        others = [makeAnnotation(instance, user, "circle") for _ in range(2)]

        client.delete(detailUrl(row.pk))

        assert Annotation.objects.filter(deleted_at__isnull=True).count() == len(others)
