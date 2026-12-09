import pytest
from django.core.management import call_command

from app_auth.enums import UserTypeEnum
from app_auth.models import User


@pytest.mark.django_db
class TestUserTypeDefaults:
    def test_create_without_user_type_is_norm_user(self):
        user = User.objects.create(email="a@example.com", username="a@example.com")
        assert user.user_type == UserTypeEnum.NORM_USER.value

    def test_create_user_without_user_type_is_norm_user(self):
        user = User.objects.create_user(
            email="b@example.com", username="b@example.com", password="pw-123456"
        )
        assert user.user_type == UserTypeEnum.NORM_USER.value

    def test_create_superuser_is_admin(self):
        user = User.objects.create_superuser(
            username="root@example.com",
            email="root@example.com",
            password="pw-123456",
        )
        assert user.user_type == UserTypeEnum.ADMIN.value
        assert user.is_superuser and user.is_staff

    def test_createsuperuser_command_makes_admin(self, monkeypatch):
        monkeypatch.setenv("DJANGO_SUPERUSER_PASSWORD", "pw-123456")
        call_command(
            "createsuperuser",
            interactive=False,
            email="cmd@example.com",
            username="cmd@example.com",
            verbosity=0,
        )
        user = User.objects.get(email="cmd@example.com")
        assert user.user_type == UserTypeEnum.ADMIN.value
