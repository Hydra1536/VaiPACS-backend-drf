from django.urls import path


from app_auth.v1_api.views.auth_verify_views import LoginOTPVerifyView
from app_auth.v1_api.views.basic_profile_views import (
    GetUserBasicInfoAPIView,
    UserPermissionsView,
)
from .views import auth_views

app_name = "v1"

urlpatterns = [
    path("login", auth_views.LoginView.as_view(), name="login"),
    # the second step of login when MFA asks for an emailed code
    path("login-otp-verify", LoginOTPVerifyView.as_view(), name="login-otp-verify"),
    path(
        "change-password",
        auth_views.ChangePasswordView.as_view(),
        name="change-password",
    ),
    path("logout", auth_views.LogoutView.as_view(), name="logout"),
    path(
        "refresh-tokens", auth_views.RefreshTokenView.as_view(), name="refresh-tokens"
    ),
    path(
        "reset-password-token",
        auth_views.ResetPasswordTokenView.as_view(),
        name="reset-password-token",
    ),
    path(
        "reset-password", auth_views.ResetPasswordView.as_view(), name="reset-password"
    ),
    path("user-basic-info", GetUserBasicInfoAPIView.as_view(), name="user-basic-info"),
    path("user-permissions", UserPermissionsView.as_view(), name="user-permissions"),
]
