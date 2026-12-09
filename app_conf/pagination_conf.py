from rest_framework.pagination import PageNumberPagination


class CustomPageNumberPagination(PageNumberPagination):
    page_size = 10  # Number of items per page. You can also set this in your settings.
    page_size_query_param = (
        "page_size"  # Client can set page size by appending ?page_size=XX
    )
    max_page_size = 1000  # Maximum limit


c_paginator = CustomPageNumberPagination()
