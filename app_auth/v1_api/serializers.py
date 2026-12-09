from drf_spectacular.utils import extend_schema_field
from rest_framework import serializers

from utils_common.swagger_utils import NULLABLE_URL_FIELD
from app_auth.models import User


class LoginSerializer(serializers.Serializer):
    email = serializers.EmailField()
    password = serializers.CharField()


class ResetPasswordTokenViewSerializer(serializers.Serializer):
    email = serializers.EmailField()


class ResetPasswordViewSerializer(serializers.Serializer):
    email = serializers.EmailField()
    password = serializers.CharField()
    token = serializers.CharField()


class UserModelSerializer(serializers.ModelSerializer):
    # To ensure the image field returns the full URL, use SerializerMethodField or Serializer's `to_representation`
    profile_img = serializers.SerializerMethodField()

    class Meta:
        model = User
        fields = [
            "id",
            "email",
            "username",
            "first_name",
            "last_name",
            "phone",
            "profile_img",
            "user_type",
            "is_staff",
            "is_active",
            "date_joined",
            "email_verified_at",
            "phone_verified_at",
            "deleted_at",
            "last_login",
            "is_superuser",
        ]
        read_only_fields = [
            "id",
            "is_superuser",
            "is_staff",
            "date_joined",
            "last_login",
            "social_auth_name",
        ]

    @extend_schema_field(NULLABLE_URL_FIELD)
    def get_profile_img(self, obj):
        """Returns the full URL for the profile image."""
        request = self.context.get("request")
        if obj.profile_img:
            return (
                request.build_absolute_uri(obj.profile_img.url)
                if request
                else obj.profile_img.url
            )
        return None

    def create(self, validated_data):
        # Remove password from validated_data as we handle it securely below
        password = validated_data.pop("password", None)
        user = super().create(validated_data)
        if password:
            user.set_password(password)
            user.save()
        return user

    def update(self, instance, validated_data):
        # Handle password separately to securely hash it
        password = validated_data.pop("password", None)
        for attr, value in validated_data.items():
            setattr(instance, attr, value)
        if password:
            instance.set_password(password)
        instance.save()
        return instance


# ------------------ response docs only (named swagger components) ------------------


class TokenPairSerializer(serializers.Serializer):
    access_token = serializers.CharField()
    refresh_token = serializers.CharField()


class LoginResultSerializer(serializers.Serializer):
    """`status` tells the client which fields are present."""

    status = serializers.ChoiceField(choices=["success", "otp"])
    # status = "success"
    access_token = serializers.CharField(required=False)
    refresh_token = serializers.CharField(required=False)
    user_type = serializers.CharField(required=False)
    email_verified = serializers.IntegerField(required=False)
    # status = "otp"
    platform = serializers.ChoiceField(choices=["email", "sms"], required=False)
    phone = serializers.CharField(required=False, allow_null=True)
    email = serializers.EmailField(required=False)


class UserPermissionsSerializer(serializers.Serializer):
    """What the logged-in user can do in the admin area (UI only; the API enforces)."""

    class UserRoleSerializer(serializers.Serializer):
        id = serializers.IntegerField()
        name = serializers.CharField()

    is_superuser = serializers.BooleanField()
    is_admin = serializers.BooleanField()
    roles = UserRoleSerializer(many=True)
    permissions = serializers.ListField(
        child=serializers.CharField(), help_text='e.g. "app_ris.view_order"'
    )
    modules = serializers.DictField(
        child=serializers.ListField(child=serializers.CharField()),
        help_text='module -> actions, e.g. {"orders": ["view", "edit"]}',
    )
