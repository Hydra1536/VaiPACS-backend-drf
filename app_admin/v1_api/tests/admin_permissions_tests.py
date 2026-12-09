import pytest
from django.contrib.auth.models import Group, Permission
from django.core.management import CommandError, call_command
from django.urls import URLPattern, URLResolver, get_resolver, reverse
from django.urls.converters import UUIDConverter
from rest_framework import status

from app_auth.enums import UserTypeEnum
from app_auth.management.commands.grant_full_admin_role import FULL_ACCESS_ROLE
from utils_common.base_views import AdminBaseAPIView
from utils_common.permission_catalogue import getCataloguedPerms
from utils_common.test_utils import assertError

UNKNOWN_UUID = "00000000-0000-0000-0000-000000000000"


def adminRoutes(patterns=None, namespace=""):
    """(url name, view class, path kwargs) for every AdminBaseAPIView route."""
    for pattern in get_resolver().url_patterns if patterns is None else patterns:
        if isinstance(pattern, URLResolver):
            prefix = (
                f"{namespace}{pattern.namespace}:" if pattern.namespace else namespace
            )
            yield from adminRoutes(pattern.url_patterns, prefix)
        elif isinstance(pattern, URLPattern):
            view_class = getattr(pattern.callback, "view_class", None)
            if view_class and issubclass(view_class, AdminBaseAPIView):
                kwargs = {
                    name: UNKNOWN_UUID
                    if isinstance(converter, UUIDConverter)
                    else 999999
                    for name, converter in pattern.pattern.converters.items()
                }
                yield f"{namespace}{pattern.name}", view_class, kwargs


def implementedMethods(view_class):
    return [
        method.upper()
        for method in view_class.http_method_names
        if method not in ("options", "head") and hasattr(view_class, method)
    ]


ROUTES = list(adminRoutes())
CASES = [
    pytest.param(
        name, kwargs, method, view_class.required_perms[method], id=f"{method} {name}"
    )
    for name, view_class, kwargs in ROUTES
    for method in implementedMethods(view_class)
]


def permissionObjects(perm_names):
    perms = []
    for perm_name in perm_names:
        app_label, codename = perm_name.split(".")
        perms.append(
            Permission.objects.get(content_type__app_label=app_label, codename=codename)
        )
    return perms


@pytest.fixture
def admin_with_perms(create_user_and_client_for_test_case):
    """An admin (not superuser) whose only role grants `perm_names`."""

    def make(perm_names, email="role-admin@example.com"):
        user, client, _ = create_user_and_client_for_test_case(
            user_kwargs={
                "email": email,
                "username": email,
                "user_type": UserTypeEnum.ADMIN.value,
            }
        )
        role = Group.objects.create(name=f"role for {email}")
        role.permissions.set(permissionObjects(perm_names))
        user.groups.add(role)
        return user, client

    return make


def test_admin_routes_found():
    assert len(ROUTES) >= 12


def test_every_admin_method_declares_catalogued_existing_perms(db):
    catalogued = getCataloguedPerms()
    problems = []
    for name, view_class, _ in ROUTES:
        for method in implementedMethods(view_class):
            perms = view_class.required_perms.get(method)
            if not perms:
                problems.append(f"{method} {name}: no required_perms")
                continue
            for perm in perms:
                if perm not in catalogued:
                    problems.append(
                        f"{method} {name}: {perm} not in a permission_modules"
                    )
                else:
                    try:
                        permissionObjects([perm])
                    except Permission.DoesNotExist:
                        problems.append(f"{method} {name}: {perm} missing in DB")
    assert problems == [], "\n".join(problems)


# HTTP method -> Django permission action. A deliberate exception (a custom
# permission on a write) goes in ACTION_EXCEPTIONS with a reason.
METHOD_ACTIONS = {
    "GET": "view_",
    "POST": "add_",
    "PUT": "change_",
    "PATCH": "change_",
    "DELETE": "delete_",
}
ACTION_EXCEPTIONS: set[tuple[str, str]] = {
    # assigning roles is its own permission (app_auth.assign_role), not editing the user
    ("PUT", "app_admin:v1:user-roles"),
    # a bulk delete that carries a password, so it's a POST
    ("POST", "app_audit:v1:admin-log-purge"),
    # cancelling changes the order's status, so it needs change_order
    ("POST", "app_ris:v1:admin-order-cancel"),
    # complete / reopen change the study (and order status), so change_study
    ("POST", "app_imaging:v1:admin-study-complete"),
    ("POST", "app_imaging:v1:admin-study-reopen"),
    # the comparison picker and link are one custom permission (Radiologist only)
    ("GET", "app_imaging:v1:admin-study-prior-studies"),
    ("PUT", "app_imaging:v1:admin-study-comparison"),
    # signing is its own custom permission (app_report.sign_report)
    ("POST", "app_report:v1:admin-report-sign"),
    # the body decides: priority needs change_order, assigned_to assign_order
    ("PATCH", "app_ris:v1:admin-order-detail"),
    # the assign menu's radiologist list belongs to assigning, not to viewing users
    ("GET", "app_ris:v1:admin-readers"),
    # import by accession and attach are their own custom permissions
    ("POST", "app_imaging:v1:admin-import"),
    ("POST", "app_imaging:v1:admin-unmatched-attach"),
}


def test_permission_action_matches_http_method():
    problems = [
        f"{method} {name}: {perm} should start with {METHOD_ACTIONS[method]}"
        for name, view_class, _ in ROUTES
        for method in implementedMethods(view_class)
        if (method, name) not in ACTION_EXCEPTIONS
        for perm in view_class.required_perms.get(method, [])
        if not perm.split(".")[1].startswith(METHOD_ACTIONS[method])
    ]
    assert problems == [], "\n".join(problems)


def callRoute(client, name, kwargs, method):
    return getattr(client, method.lower())(
        reverse(name, kwargs=kwargs), {}, format="json"
    )


@pytest.mark.django_db
@pytest.mark.parametrize("name,kwargs,method,perms", CASES)
def test_method_requires_exactly_its_permission(
    admin_with_perms, name, kwargs, method, perms
):
    _, allowed_client = admin_with_perms(perms, email="allowed@example.com")
    assert callRoute(allowed_client, name, kwargs, method).status_code != 403

    others = sorted(getCataloguedPerms() - set(perms))
    _, denied_client = admin_with_perms(others, email="denied@example.com")
    assertError(
        callRoute(denied_client, name, kwargs, method),
        status.HTTP_403_FORBIDDEN,
        "permission_denied",
    )


# ------------------ grant_full_admin_role command ------------------


@pytest.mark.django_db
def test_grant_full_admin_role_gives_every_catalogued_permission(admin_with_perms):
    user, client = admin_with_perms([], email="new-admin@example.com")
    assert client.get(reverse("app_admin:v1:user-list")).status_code == 403

    call_command("grant_full_admin_role", "--email", user.email)
    call_command("grant_full_admin_role", "--email", user.email)  # idempotent

    role = Group.objects.get(name=FULL_ACCESS_ROLE)
    granted = {
        f"{p.content_type.app_label}.{p.codename}" for p in role.permissions.all()
    }
    assert granted == getCataloguedPerms()
    assert user.groups.filter(name=FULL_ACCESS_ROLE).count() == 1
    assert client.get(reverse("app_admin:v1:user-list")).status_code == 200


@pytest.mark.django_db
def test_grant_full_admin_role_rejects_non_admins(create_new_test_user):
    user = create_new_test_user()
    with pytest.raises(CommandError, match="only apply to admins"):
        call_command("grant_full_admin_role", "--email", user.email)
    assert not Group.objects.filter(name=FULL_ACCESS_ROLE).exists()


@pytest.mark.django_db
def test_grant_full_admin_role_unknown_email():
    with pytest.raises(CommandError, match="No user"):
        call_command("grant_full_admin_role", "--email", "nobody@example.com")
