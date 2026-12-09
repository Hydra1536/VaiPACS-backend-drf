import pytest
from rest_framework.test import APIClient
from rest_framework_simplejwt.tokens import RefreshToken
from app_auth.enums import UserTypeEnum
from app_auth.models import User
from typing import Callable, Optional, Dict, Any, Tuple
from django.core.cache import cache


# this fixture ensures that caching is cleared at each test case
@pytest.fixture(autouse=True)
def clear_cache_before_each_test():
    cache.clear()


@pytest.fixture
def create_user_and_client_for_test_case(
    db,
) -> Callable[[Optional[Dict[str, Any]], str], Tuple[User, APIClient, Dict[str, str]]]:
    def make_user(
        user_kwargs: Optional[Dict[str, Any]] = None, password: str = "testpass123"
    ) -> Tuple[User, APIClient, Dict[str, str]]:
        user_data = {
            "email": "test@example.com",
            "username": "test@example.com",
            "first_name": "Test",
            "last_name": "User",
            "user_type": UserTypeEnum.NORM_USER.value,
        }
        if user_kwargs:
            user_data.update(user_kwargs)

        user = User.objects.create_user(password=password, **user_data)

        refresh = RefreshToken.for_user(user)
        access_token = str(refresh.access_token)  # type: ignore[attr-defined]  # stubs type for_user() as Token
        refresh_token = str(refresh)

        client = APIClient()
        client.credentials(HTTP_AUTHORIZATION=f"Bearer {access_token}")

        return (
            user,
            client,
            {
                "access": access_token,
                "refresh": refresh_token,
            },
        )

    return make_user


@pytest.fixture
def api_client():
    return APIClient()


@pytest.fixture
def login_user(db):
    def make_user(user_kwargs=None, password="securepassword123"):
        data = {
            "email": "loginuser@example.com",
            "username": "loginuser@example.com",
            "first_name": "Login",
            "last_name": "User",
            "user_type": UserTypeEnum.NORM_USER.value,
        }
        if user_kwargs:
            data.update(user_kwargs)
        user = User.objects.create_user(password=password, **data)
        return user, password

    return make_user


@pytest.fixture
def create_new_test_user(db):
    def make_user(user_kwargs=None):
        defaults = {
            "email": "testnewuser@example.com",
            "username": "testnewuser@example.com",
            "first_name": "TestFoo",
            "last_name": "Bar",
            "user_type": UserTypeEnum.NORM_USER.value,
            "password": "irrelevant",
            "social_auth_name": None,
        }
        if user_kwargs:
            defaults.update(user_kwargs)
        return User.objects.create_user(**defaults)

    return make_user
