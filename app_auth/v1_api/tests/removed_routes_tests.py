"""Boilerplate removed in phase 7 (blog, support, public API, sign-up, OTP login by
email/phone, Google, delete account, profile image, dashboard summary) must be gone
(404) while the staff sign-in surface still works. Synthetic data only."""

import pytest
from django.urls import reverse

REMOVED = [
    "/blog/v1/",
    "/blog/v1/admin/blogs",
    "/support/v1/contact-us",
    "/support/v1/support-info",
    "/support/v1/admin/requests",
    "/public/v1/timezones",
    "/auth/v1/register",
    "/auth/v1/login-otp-email",
    "/auth/v1/login-otp-phone",
    "/auth/v1/google",
    "/auth/v1/delete-account",
    "/auth/v1/upload-profile-image",
    "/app-admin/v1/dashboard-summary",
]

KEPT = [
    "app_auth:v1:login",
    "app_auth:v1:refresh-tokens",
    "app_auth:v1:logout",
    "app_auth:v1:reset-password-token",
    "app_auth:v1:reset-password",
    "app_auth:v1:change-password",
    "app_auth:v1:user-permissions",
    "app_auth:v1:login-otp-verify",
]


@pytest.mark.django_db
class TestRemovedRoutes:
    # BT7.80
    @pytest.mark.parametrize("path", REMOVED)
    @pytest.mark.parametrize("method", ["get", "post"])
    def test_removed_path_is_404_for_anonymous(self, api_client, path, method):
        assert getattr(api_client, method)(path).status_code == 404

    # BT7.81
    @pytest.mark.parametrize("path", REMOVED)
    def test_removed_path_is_404_for_a_signed_in_user(
        self, create_user_and_client_for_test_case, path
    ):
        _, client, _ = create_user_and_client_for_test_case()

        assert client.get(path).status_code == 404
        assert client.post(path, {}, format="json").status_code == 404

    # BT7.82
    def test_removed_apps_are_not_installed_as_url_namespaces(self):
        from django.urls import NoReverseMatch

        for name in ("app_blog:v1:blog-list", "app_support:v1:contact-us"):
            with pytest.raises(NoReverseMatch):
                reverse(name)

    # BT7.83
    @pytest.mark.parametrize("name", KEPT)
    def test_kept_routes_exist_and_are_not_404(self, api_client, name):
        resp = api_client.post(reverse(name), {}, format="json")

        # 401 / 405 / 422 are fine: the route is there and guarded or validating
        assert resp.status_code in (200, 401, 403, 405, 422)

    # BT7.84
    def test_login_still_works(self, login_user, api_client):
        user, password = login_user()

        resp = api_client.post(
            reverse("app_auth:v1:login"),
            {"email": user.email, "password": password},
            format="json",
        )

        assert resp.status_code == 200

    # BT7.85
    def test_removed_routes_are_absent_from_the_schema(self):
        from drf_spectacular.generators import SchemaGenerator

        schema = SchemaGenerator().get_schema(request=None, public=True)
        paths = " ".join(schema["paths"])

        for fragment in ("blog", "contact-us", "support-info", "dashboard-summary"):
            assert fragment not in paths
        assert "login-otp-email" not in paths and "delete-account" not in paths
