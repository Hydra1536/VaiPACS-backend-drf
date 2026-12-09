from django.contrib.auth.models import Group
from rest_framework import serializers

from app_admin.utils import getRolePermNames
from app_auth.models import User
from utils_common.permission_catalogue import getCataloguedPerms


class RoleSummarySerializer(serializers.ModelSerializer):
    class Meta:
        model = Group
        fields = ["id", "name"]


class UserListQuerySerializer(serializers.Serializer):
    search = serializers.CharField(
        required=False,
        allow_blank=True,
        max_length=80,
        help_text=(
            "Up to 80 characters. Every word must appear in some column (contains, "
            "case-insensitive): email, name, phone, role, status, last sign-in date "
            "(any common format, day first)."
        ),
    )
    page = serializers.IntegerField(required=False, help_text="Page number")
    page_size = serializers.IntegerField(
        required=False, help_text="Number of items per page"
    )


class UserListSerializer(serializers.ModelSerializer):
    # prefetch "groups" on the queryset (roles = Django groups)
    roles = RoleSummarySerializer(source="groups", many=True, read_only=True)

    class Meta:
        model = User
        fields = [
            "id",
            "username",
            "email",
            "first_name",
            "last_name",
            "user_type",
            "roles",
            "is_active",
            "is_staff",
            "is_superuser",
            "last_login",
            "date_joined",
        ]


class StaffCreateSerializer(serializers.Serializer):
    email = serializers.EmailField(max_length=254)
    first_name = serializers.CharField(max_length=80)
    last_name = serializers.CharField(max_length=80)
    role_ids = serializers.ListField(
        child=serializers.IntegerField(min_value=1), allow_empty=False
    )

    def validate_email(self, value):
        return value.lower()

    def validate_role_ids(self, value):
        return UserRolesWriteSerializer().validate_role_ids(value)


# ------------------ roles ------------------


class RoleSerializer(serializers.ModelSerializer):
    """Queryset must come from getRoleQueryset() (annotated user_count)."""

    permissions = serializers.SerializerMethodField()
    user_count = serializers.IntegerField(read_only=True)

    class Meta:
        model = Group
        fields = ["id", "name", "permissions", "user_count"]

    def get_permissions(self, obj) -> list[str]:
        return sorted(getRolePermNames(obj))


class RoleWriteSerializer(serializers.Serializer):
    """PUT replaces the whole permission list."""

    name = serializers.CharField(max_length=150)
    permissions = serializers.ListField(
        child=serializers.CharField(),
        allow_empty=True,
        help_text='Django permission names from GET /permissions, e.g. "app_ris.view_order"',
    )

    def validate_name(self, value):
        return value.strip()

    def validate_permissions(self, value):
        unknown = sorted(set(value) - getCataloguedPerms())
        if unknown:
            raise serializers.ValidationError(
                f"Unknown or not grantable: {', '.join(unknown)}"
            )
        return sorted(set(value))


class UserRolesWriteSerializer(serializers.Serializer):
    """PUT replaces all of the user's roles."""

    role_ids = serializers.ListField(
        child=serializers.IntegerField(min_value=1), allow_empty=True
    )

    def validate_role_ids(self, value):
        ids = set(value)
        found = set(Group.objects.filter(id__in=ids).values_list("id", flat=True))
        missing = sorted(ids - found)
        if missing:
            raise serializers.ValidationError(
                f"Unknown role ids: {', '.join(map(str, missing))}"
            )
        return sorted(ids)


class UserRolesSerializer(serializers.Serializer):
    user_id = serializers.IntegerField()
    roles = RoleSummarySerializer(many=True)


class PermissionModuleSerializer(serializers.Serializer):
    module = serializers.CharField()
    # docs only: the metaclass moves declared fields out, so Field.label still works
    label = serializers.CharField()  # type: ignore[assignment]
    actions = serializers.DictField(
        child=serializers.CharField(), help_text="action -> permission name"
    )
