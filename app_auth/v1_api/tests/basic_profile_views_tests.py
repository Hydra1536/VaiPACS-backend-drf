from utils_common.test_utils import assertError, assertSuccess
import pytest
from django.urls import reverse
from rest_framework import status


# ***************** GetUserBasicInfoAPIView test start **********
@pytest.mark.django_db
class TestGetUserBasicInfoAPI:
    endpoint = reverse("app_auth:v1:user-basic-info")

    def test_get_basic_info_authenticated(self, create_user_and_client_for_test_case):
        user, client, _ = create_user_and_client_for_test_case(
            {
                "email": "john@example.com",
                "first_name": "John",
                "last_name": "Doe",
                "phone": "+1234567890",
            }
        )

        response = client.get(self.endpoint)

        data = assertSuccess(response, status.HTTP_200_OK)

        assert data["email"] == "john@example.com"
        assert data["first_name"] == "John"
        assert data["last_name"] == "Doe"
        assert data["phone"] == "+1234567890"

    def test_get_basic_info_unauthenticated(self, api_client):
        response = api_client.get(self.endpoint)

        assertError(response, status.HTTP_401_UNAUTHORIZED, "not_authenticated")


# ***************** GetUserBasicInfoAPIView test end **********
