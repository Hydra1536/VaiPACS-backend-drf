from django.db import models

from django.contrib.auth.models import AbstractUser, UserManager
from django.utils import timezone

from app_auth.enums import UserTypeEnum


class AppUserManager(UserManager):
    def create_superuser(
        self, username=None, email=None, password=None, **extra_fields
    ):
        # user_type defaults to norm_user; superusers are admins of this API
        extra_fields.setdefault("user_type", UserTypeEnum.ADMIN.value)
        return super().create_superuser(username, email, password, **extra_fields)


class User(AbstractUser):
    id = models.AutoField(primary_key=True)
    email = models.EmailField(unique=True, max_length=254)
    username = models.CharField(unique=True, max_length=150)
    password = models.CharField(max_length=128, null=True)  # type: ignore[assignment]  # nullable on purpose
    last_login = models.DateTimeField(blank=True, null=True)
    is_superuser = models.BooleanField(default=False, blank=True, null=True)
    first_name = models.CharField(max_length=150, blank=True, null=True)  # type: ignore[assignment]  # nullable on purpose
    last_name = models.CharField(max_length=150, blank=True, null=True)  # type: ignore[assignment]  # nullable on purpose
    phone = models.CharField(max_length=55, unique=True, blank=True, null=True)
    profile_img = models.ImageField(upload_to="profile_images/", blank=True, null=True)
    social_auth_name = models.CharField(max_length=55, blank=True, null=True)
    user_type = models.CharField(max_length=20, default=UserTypeEnum.NORM_USER.value)
    is_staff = models.BooleanField(default=False)
    is_active = models.BooleanField(default=True)
    date_joined = models.DateTimeField(default=timezone.now, blank=True, null=True)  # type: ignore[assignment]  # nullable on purpose
    email_verified_at = models.DateTimeField(blank=True, null=True)
    phone_verified_at = models.DateTimeField(blank=True, null=True)
    deleted_at = models.DateTimeField(blank=True, null=True)

    USERNAME_FIELD = "email"
    REQUIRED_FIELDS = ["username"]

    objects = AppUserManager()  # type: ignore[misc]  # stubs: ClassVar on AbstractUser

    class Meta(AbstractUser.Meta):  # type: ignore[name-defined]  # exists at runtime
        # db_table = 'users'
        permissions = [("assign_role", "Can assign roles to admins")]

    def __str__(self):
        return self.email
