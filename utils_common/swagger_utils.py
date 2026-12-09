from functools import cache

from rest_framework import serializers

# documents a SerializerMethodField returning an absolute URL or None
NULLABLE_URL_FIELD = {"type": "string", "format": "uri", "nullable": True}

# Factories are cached: drf-spectacular names components after the class, and two
# classes with the same name would collide. Same arguments -> same class.


@cache
def getSwaggerPaginatedResponseSerializer(item_serializer):
    name = f"Paginated{item_serializer.__name__}Response"

    class PaginatedResponseSerializer(serializers.Serializer):
        count = serializers.IntegerField()
        next = serializers.URLField(allow_null=True)
        previous = serializers.URLField(allow_null=True)
        results = item_serializer(many=True)

    PaginatedResponseSerializer.__name__ = name
    return PaginatedResponseSerializer


@cache
def getSwaggerSuccessResponseSerializer(data_serializer, many=False, nullable=False):
    """Documents {"msg", "data"} where data is data_serializer (or a list of it).
    nullable=True: data can also be null."""
    name = data_serializer.__name__.removesuffix("Serializer")
    name = (
        f"{name}{'List' if many else ''}{'Nullable' if nullable else ''}SuccessResponse"
    )

    class SuccessResponseSerializer(serializers.Serializer):
        msg = serializers.CharField()
        data = data_serializer(many=many, allow_null=nullable)

    SuccessResponseSerializer.__name__ = name
    return SuccessResponseSerializer


class MessageResponseSerializer(serializers.Serializer):
    """{"msg", "data": null}: a success with nothing to return."""

    msg = serializers.CharField()
    data = serializers.JSONField(allow_null=True, default=None)  # type: ignore[assignment]


def getSwaggerQueryParamsSerializer(
    extra_fields: dict | None = None, ref_name=None, pagination_fields=True
):
    """
    Returns a query param serializer with default pagination fields + any custom fields.
    Use it as extendSchema(parameters=[...]).
    """
    extra_fields = extra_fields or {}

    # Define the base fields
    paginated_fields = {
        "page": serializers.IntegerField(required=False, help_text="Page number"),
        "page_size": serializers.IntegerField(
            required=False, help_text="Number of items per page"
        ),
    }

    # Merge with any additional fields
    all_fields = {}
    if pagination_fields:
        all_fields.update(paginated_fields)
    all_fields.update(extra_fields)

    # Dynamically build the serializer class
    return type(
        ref_name or "QueryParamsSerializer", (serializers.Serializer,), all_fields
    )
