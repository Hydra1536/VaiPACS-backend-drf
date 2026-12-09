import json
from datetime import datetime, timezone

from django.contrib.auth.models import Group
from django.core import mail
from utils_common.test_utils import (
    assertError,
    assertPaginated,
    assertSuccess,
    assertValidationError,
)
from django.urls import reverse
import pytest
from rest_framework import status
from app_audit import actions as audit_actions
from app_audit.models import AuditLog
from app_audit.test_utils import assertAudited, assertNoSecretInAudit
from app_auth.enums import UserTypeEnum
from app_auth.models import User
from app_ris.test_utils import makeStaff


@pytest.mark.django_db
class TestUsersViews:
    def test_get_users_list_admin(self, create_user_and_client_for_test_case):
        # Setup
        url = reverse("app_admin:v1:user-list")
        _, admin_client, _ = create_user_and_client_for_test_case(
            user_kwargs={
                "user_type": UserTypeEnum.ADMIN.value,
                "is_superuser": True,
                "email": "admin@example.com",
            }
        )

        # Create some extra users to list
        User.objects.create(username="user1", email="user1@example.com")
        User.objects.create(username="user2", email="user2@example.com")

        # Test
        resp = admin_client.get(url)

        # Verify
        # 1 admin + 2 created users = 3 total
        assert len(assertPaginated(resp)) >= 3

    def test_get_users_list_non_admin(self, create_user_and_client_for_test_case):
        # Setup
        url = reverse("app_admin:v1:user-list")
        _, user_client, _ = create_user_and_client_for_test_case(
            user_kwargs={
                "user_type": UserTypeEnum.NORM_USER.value,
                "email": "user@example.com",
            }
        )

        # Test
        resp = user_client.get(url)

        # Verify
        assertError(resp, status.HTTP_403_FORBIDDEN, "permission_denied")

    def test_get_single_user_admin(self, create_user_and_client_for_test_case):
        # Setup
        target_user = User.objects.create(username="target", email="target@example.com")
        url = reverse("app_admin:v1:user-detail", kwargs={"pk": target_user.pk})

        _, admin_client, _ = create_user_and_client_for_test_case(
            user_kwargs={
                "user_type": UserTypeEnum.ADMIN.value,
                "is_superuser": True,
                "email": "admin@example.com",
            }
        )

        # Test
        resp = admin_client.get(url)

        # Verify
        data = assertSuccess(resp, status.HTTP_200_OK)
        assert data["email"] == target_user.email
        assert data["username"] == target_user.username

    def test_delete_user_admin(self, create_user_and_client_for_test_case):
        # Setup
        target_user = User.objects.create(
            username="to_delete", email="delete@example.com"
        )
        url = reverse("app_admin:v1:user-detail", kwargs={"pk": target_user.pk})

        _, admin_client, _ = create_user_and_client_for_test_case(
            user_kwargs={
                "user_type": UserTypeEnum.ADMIN.value,
                "is_superuser": True,
                "email": "admin@example.com",
            }
        )

        # Test
        resp = admin_client.delete(url)

        # Verify
        assert resp.status_code == status.HTTP_204_NO_CONTENT
        assert not User.objects.filter(pk=target_user.pk).exists()

    def test_delete_self_failure(self, create_user_and_client_for_test_case):
        # Setup
        admin_email = "admin_self@example.com"
        admin_user, admin_client, _ = create_user_and_client_for_test_case(
            user_kwargs={
                "user_type": UserTypeEnum.ADMIN.value,
                "is_superuser": True,
                "email": admin_email,
            }
        )

        url = reverse("app_admin:v1:user-detail", kwargs={"pk": admin_user.pk})

        # Test
        resp = admin_client.delete(url)

        # Verify
        assertError(resp, status.HTTP_422_UNPROCESSABLE_ENTITY, "cannot_delete_self")
        assert User.objects.filter(pk=admin_user.pk).exists()


@pytest.fixture
def admin_client(create_user_and_client_for_test_case):
    _, client, _ = create_user_and_client_for_test_case(
        user_kwargs={
            "user_type": UserTypeEnum.ADMIN.value,
            "is_superuser": True,
            "email": "admin@example.com",
        }
    )
    return client


@pytest.mark.django_db
@pytest.mark.parametrize("method", ["get", "delete"])
def test_unknown_user_is_404(admin_client, method):
    url = reverse("app_admin:v1:user-detail", kwargs={"pk": 999999})
    resp = getattr(admin_client, method)(url)
    assert assertError(resp, status.HTTP_404_NOT_FOUND, "not_found") == "User not found"


@pytest.mark.django_db
class TestUsersSearch:
    URL = reverse("app_admin:v1:user-list")

    @pytest.fixture(autouse=True)
    def users(self):
        User.objects.create(
            username="alice",
            email="alice@example.com",
            first_name="Alice",
            last_name="Smith",
            phone="+8801711000001",
        )
        User.objects.create(
            username="bob",
            email="bob@other.org",
            first_name="Bob",
            last_name="Jones",
            phone="+8801999000002",
        )

    def searchEmails(self, admin_client, term):
        resp = admin_client.get(self.URL, {"search": term})
        return {user["email"] for user in assertPaginated(resp)}

    @pytest.mark.parametrize(
        "term",
        ["ALICE@EXAMPLE", "aLiCe", "smith", "SMI", "1711000001"],
    )
    def test_search_matches_each_field_case_insensitive(self, admin_client, term):
        assert self.searchEmails(admin_client, term) == {"alice@example.com"}

    def test_no_match_is_an_empty_page(self, admin_client):
        resp = admin_client.get(self.URL, {"search": "nobody-matches-this"})
        assert assertPaginated(resp) == []
        assert resp.data["count"] == 0

    def test_blank_search_lists_everyone(self, admin_client):
        emails = self.searchEmails(admin_client, "  ")
        assert {"alice@example.com", "bob@other.org"} <= emails

    def test_page_params_are_optional(self, admin_client):
        assertPaginated(admin_client.get(self.URL))


def staffBody(role_ids, **overrides):
    body = {
        "email": "new.staff@example.com",
        "first_name": "New",
        "last_name": "Staff",
        "role_ids": role_ids,
    }
    body.update(overrides)
    return body


def getRoleId(name):
    return Group.objects.get(name=name).pk


@pytest.mark.django_db
class TestCreateStaff:
    URL_NAME = "app_admin:v1:user-list"

    def test_create_staff(self):
        admin, client = makeStaff("Admin", email="boss@example.com")

        resp = client.post(
            reverse(self.URL_NAME), staffBody([getRoleId("Admin")]), format="json"
        )

        data = assertSuccess(resp, 201)
        user = User.objects.get(email="new.staff@example.com")
        assert data["id"] == user.pk
        assert user.user_type == UserTypeEnum.ADMIN.value
        assert not user.has_usable_password()
        assert [group.name for group in user.groups.all()] == ["Admin"]
        assert [role["name"] for role in data["roles"]] == ["Admin"]
        assert not user.is_superuser
        # set-password email goes to the new user only
        assert len(mail.outbox) == 1
        assert mail.outbox[0].to == ["new.staff@example.com"]
        row = assertAudited(audit_actions.USER_CREATE, actor=admin, target=user)
        assert row.changes["user_type"] == [None, "admin"]
        assert row.category == "write"

    @pytest.mark.parametrize("role", ["Front desk", "Technologist", None])
    def test_create_staff_denied(
        self, role, api_client, create_user_and_client_for_test_case
    ):
        _, norm_client, _ = create_user_and_client_for_test_case()
        _, staff_client = makeStaff(role)
        body = staffBody([getRoleId("Technologist")])

        assertError(
            norm_client.post(reverse(self.URL_NAME), body, format="json"),
            403,
            "permission_denied",
        )
        assertError(
            staff_client.post(reverse(self.URL_NAME), body, format="json"),
            403,
            "permission_denied",
        )
        assert (
            api_client.post(reverse(self.URL_NAME), body, format="json").status_code
            == 401
        )
        assert not User.objects.filter(email="new.staff@example.com").exists()
        assert mail.outbox == []

    def test_create_staff_email_taken(self):
        _, client = makeStaff("Admin")
        makeStaff("Admin", email="taken@example.com")
        count = User.objects.count()

        resp = client.post(
            reverse(self.URL_NAME),
            staffBody([getRoleId("Admin")], email="TAKEN@Example.com"),
            format="json",
        )

        assertError(resp, 409, "email_taken")
        assert User.objects.count() == count
        assert mail.outbox == []

    def test_create_staff_email_is_lowercased(self):
        _, client = makeStaff("Admin")

        resp = client.post(
            reverse(self.URL_NAME),
            staffBody([getRoleId("Admin")], email="Mixed.Case@Example.com"),
            format="json",
        )

        assertSuccess(resp, 201)
        assert User.objects.filter(email="mixed.case@example.com").exists()

    def test_create_staff_role_guard(self):
        # Admin does not hold the clinical permissions of "Front desk"
        _, client = makeStaff("Admin")
        count = User.objects.count()

        resp = client.post(
            reverse(self.URL_NAME), staffBody([getRoleId("Front desk")]), format="json"
        )

        assertError(resp, 403, "role_not_manageable")
        assert User.objects.count() == count
        assert mail.outbox == []
        assert not AuditLog.objects.filter(
            action=audit_actions.USER_CREATE, status="success"
        ).exists()
        failed = AuditLog.objects.get(action=audit_actions.USER_CREATE, status="failed")
        assert failed.changes == {"reason": "role_not_manageable"}

    def test_create_staff_mixed_roles_one_unmanageable(self):
        _, client = makeStaff("Admin")

        resp = client.post(
            reverse(self.URL_NAME),
            staffBody([getRoleId("Admin"), getRoleId("Radiologist")]),
            format="json",
        )

        assertError(resp, 403, "role_not_manageable")

    def test_create_staff_mass_assignment(self):
        _, client = makeStaff("Admin")

        resp = client.post(
            reverse(self.URL_NAME),
            staffBody(
                [getRoleId("Admin")],
                is_superuser=True,
                isSuperuser=True,
                is_staff=True,
                userType="norm_user",
                user_type="norm_user",
                password="Hunter2-password!",
                is_active=False,
            ),
            format="json",
        )

        assertSuccess(resp, 201)
        user = User.objects.get(email="new.staff@example.com")
        assert not user.is_superuser
        assert not user.is_staff
        assert user.is_active
        assert user.user_type == UserTypeEnum.ADMIN.value
        assert not user.has_usable_password()
        assert not user.check_password("Hunter2-password!")

    def test_create_staff_invalid(self):
        _, client = makeStaff("Admin")
        url = reverse(self.URL_NAME)
        role = getRoleId("Admin")

        assertValidationError(
            client.post(url, {}, format="json"),
            "email",
            "first_name",
            "last_name",
            "role_ids",
        )
        assertValidationError(
            client.post(url, staffBody([role], email="nope"), format="json"), "email"
        )
        assertValidationError(
            client.post(url, staffBody([]), format="json"), "role_ids"
        )
        assertValidationError(
            client.post(url, staffBody([999999]), format="json"), "role_ids"
        )
        assertValidationError(
            client.post(url, staffBody([role], first_name="A" * 81), format="json"),
            "first_name",
        )
        assertValidationError(
            client.post(url, staffBody([role], last_name=""), format="json"),
            "last_name",
        )
        assert mail.outbox == []

    def test_create_staff_no_secrets(self):
        _, client = makeStaff("Admin")

        resp = client.post(
            reverse(self.URL_NAME), staffBody([getRoleId("Admin")]), format="json"
        )

        assertSuccess(resp, 201)
        user = User.objects.get(email="new.staff@example.com")
        body = json.dumps(resp.json())
        assert "password" not in body.lower()
        assert user.password not in body
        # the emailed code never reaches the response or the audit log
        code_text = mail.outbox[0].body
        digits = [
            part for part in code_text.split() if part.isdigit() and len(part) == 6
        ]
        assert digits, "expected a 6-digit code in the email"
        assert digits[0] not in body
        assertNoSecretInAudit(user.password, digits[0])


@pytest.mark.django_db
class TestUsersSearchColumns:
    """`search` across email, names, phone, role, Active/Inactive, last sign-in."""

    URL = reverse("app_admin:v1:user-list")

    @pytest.fixture(autouse=True)
    def staff(self):
        self.zed = User.objects.create(
            username="zed",
            email="zed.q@acme.org",
            first_name="Zed",
            last_name="Quentin",
            phone="+8801700000011",
        )
        self.yan = User.objects.create(
            username="yan",
            email="yan.w@acme.org",
            first_name="Yan",
            last_name="Wexford",
            phone="+8801700000022",
            is_active=False,
        )
        User.objects.filter(pk=self.zed.pk).update(
            last_login=datetime(2024, 3, 4, 12, 0, tzinfo=timezone.utc)
        )
        self.rad, _ = makeStaff("Radiologist", email="rad.r@acme.org")
        self.tech, _ = makeStaff("Technologist", email="tech.t@acme.org")
        self.both, _ = makeStaff("Radiologist", email="both.b@acme.org")
        self.both.groups.add(Group.objects.get(name="Technologist"))

    def emails(self, client, term):
        resp = client.get(self.URL, {"search": term})
        return [user["email"] for user in assertPaginated(resp)]

    # BT1.70
    @pytest.mark.parametrize(
        "term,expected",
        [
            ("zed.q@", {"zed.q@acme.org"}),  # email part
            ("YAN.W@ACME", {"yan.w@acme.org"}),  # case-insensitive
            ("quent", {"zed.q@acme.org"}),  # last name
            ("WEXFORD", {"yan.w@acme.org"}),
            ("zed", {"zed.q@acme.org"}),  # first name
            ("00000011", {"zed.q@acme.org"}),  # phone, contains anywhere
            ("+880170000002", {"yan.w@acme.org"}),
            (
                "acme.org",
                {
                    "zed.q@acme.org",
                    "yan.w@acme.org",
                    "rad.r@acme.org",
                    "tech.t@acme.org",
                    "both.b@acme.org",
                },
            ),
        ],
    )
    def test_email_name_and_phone(self, admin_client, term, expected):
        found = self.emails(admin_client, term)

        assert set(found) == expected and len(found) == len(expected)

    # BT1.71
    @pytest.mark.parametrize(
        "term,expected",
        [
            ("radiolog", {"rad.r@acme.org", "both.b@acme.org"}),
            ("TECHNOLOGIST", {"tech.t@acme.org", "both.b@acme.org"}),
            ("ist", {"rad.r@acme.org", "tech.t@acme.org", "both.b@acme.org"}),
        ],
    )
    def test_role_name_one_row_per_user(self, admin_client, term, expected):
        found = self.emails(admin_client, term)

        # a user with two matching roles is still one row (distinct)
        assert set(found) == expected and len(found) == len(expected)

    # BT1.72
    # BUG-5 fixed: applySearch() filters once per word, so each word gets its own join
    def test_two_role_words_match_a_user_holding_both_roles(self, admin_client):
        assert self.emails(admin_client, "radiologist technologist") == [
            "both.b@acme.org"
        ]

    # BT1.73
    def test_active_and_inactive_exact_word_wins(self, admin_client):
        active = self.emails(admin_client, "active")
        inactive = self.emails(admin_client, "INACTIVE")
        either = self.emails(admin_client, "activ")

        assert "zed.q@acme.org" in active and "yan.w@acme.org" not in active
        assert inactive == ["yan.w@acme.org"]
        assert {"zed.q@acme.org", "yan.w@acme.org"} <= set(either)

    # BT1.74
    @pytest.mark.parametrize(
        "term,expected",
        [
            ("04/03/2024", ["zed.q@acme.org"]),  # day first: 4 March
            ("04-03-2024", ["zed.q@acme.org"]),
            ("2024-03-04", ["zed.q@acme.org"]),
            ("4 Mar 2024", ["zed.q@acme.org"]),
            ("March 2024", ["zed.q@acme.org"]),
            ("2024", ["zed.q@acme.org"]),
            ("03/04/2024", []),  # 3 April: nobody signed in
            ("05/03/2024", []),
            ("2025", []),
            ("31/02/2024", []),  # not a date: plain text
        ],
    )
    def test_last_sign_in_date(self, admin_client, term, expected):
        assert self.emails(admin_client, term) == expected

    # BT1.75
    @pytest.mark.parametrize(
        "term,expected",
        [
            ("zed quentin", ["zed.q@acme.org"]),
            ("quentin zed", ["zed.q@acme.org"]),
            ("zed wexford", []),  # words from two different people
            ("wexford inactive", ["yan.w@acme.org"]),
            ("wexford active", []),
            ("quentin inactive", []),
            ("zed 2024", ["zed.q@acme.org"]),
            ("zed 04/03/2024 active", ["zed.q@acme.org"]),
            ("zed   quentin", ["zed.q@acme.org"]),  # spaces collapse
            ("rad.r radiologist", ["rad.r@acme.org"]),  # email word + role word
        ],
    )
    def test_every_word_must_match_the_same_user(self, admin_client, term, expected):
        assert self.emails(admin_client, term) == expected

    # BT1.76
    @pytest.mark.parametrize(
        "term,status_code",
        [
            ("a", 200),  # no minimum length
            ("", 200),
            ("  ", 200),
            ("a" * 80, 200),
            (" " + "a" * 80 + " ", 200),
            ("a" * 81, 422),
        ],
    )
    def test_length_rules_have_no_minimum_and_cap_at_80(
        self, admin_client, term, status_code
    ):
        resp = admin_client.get(self.URL, {"search": term})

        if status_code == 200:
            assertPaginated(resp)
        else:
            assertValidationError(resp, "search")

    # BT1.77
    def test_blank_and_one_letter_searches(self, admin_client):
        everyone = set(self.emails(admin_client, ""))

        assert {"zed.q@acme.org", "yan.w@acme.org"} <= everyone
        assert set(self.emails(admin_client, "   ")) == everyone
        assert "yan.w@acme.org" in self.emails(admin_client, "y")

    # BT1.78
    @pytest.mark.parametrize(
        "term",
        [
            "%",
            "_",
            "%%",
            "'",
            '"',
            ";",
            "--",
            "' OR '1'='1",
            "1; DROP TABLE app_auth_user;--",
            '" OR ""="',
            "a\\",
            "ab\x00cd",
            "ünï😀",
            "<script>alert(1)</script>",
            "{{7*7}} ${7*7}",
            "$(id) `id`",
            "‮rtl ​zero",
            "a" * 80,
        ],
    )
    def test_injection_strings_are_inert_never_a_500(self, admin_client, term):
        before = User.objects.count()

        resp = admin_client.get(self.URL, {"search": term})

        assert resp.status_code in (200, 422), resp.content
        if resp.status_code == 200:
            assert assertPaginated(resp) == []  # a literal never matches everyone
        assert User.objects.count() == before

    # BT1.79
    def test_search_pages_and_counts_distinct_users(self, admin_client):
        body = admin_client.get(self.URL, {"search": "ist", "page_size": 2}).json()

        assert body["count"] == 3 and len(body["results"]) == 2
        assert body["next"] is not None

    # BT1.80
    def test_results_follow_the_id_order(self, admin_client):
        found = admin_client.get(self.URL, {"search": "acme.org"}).json()["results"]

        ids = [row["id"] for row in found]
        assert ids == sorted(ids)

    # BT1.81
    def test_search_text_never_reaches_the_audit_trail(self, admin_client):
        admin_client.get(self.URL, {"search": "quentin"})

        assertNoSecretInAudit("quentin")

    # BT1.82
    def test_search_does_not_expose_password_hashes(self, admin_client):
        text = admin_client.get(self.URL, {"search": "zed"}).content.decode()

        assert "password" not in text and "pbkdf2" not in text

    # BT1.83
    def test_search_is_admin_only(
        self, api_client, create_user_and_client_for_test_case
    ):
        _, user_client, _ = create_user_and_client_for_test_case(
            user_kwargs={"user_type": UserTypeEnum.NORM_USER.value, "email": "n@x.org"}
        )
        _, desk_client = makeStaff("Front desk")

        assert api_client.get(self.URL, {"search": "zed"}).status_code == 401
        assertError(
            user_client.get(self.URL, {"search": "zed"}), 403, "permission_denied"
        )
        assertError(
            desk_client.get(self.URL, {"search": "zed"}), 403, "permission_denied"
        )
