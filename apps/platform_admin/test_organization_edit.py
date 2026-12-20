
from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse

from apps.restaurants.models import Organization


User = get_user_model()


class PlatformOrganizationEditTests(TestCase):

    def setUp(self):
        self.owner = User.objects.create_superuser(
            email="platform-owner@example.test",
            password="TestPassword123!",
        )

        self.organization = Organization.objects.create(
            name="Mbas Kitchen",
            business_name="Mbas Kitchen",
            email="",
            phone_number="",
            country_code="GH",
        )

        self.client.force_login(self.owner)

        self.url = reverse(
            "platform_admin:organization_edit",
            args=[self.organization.pk],
        )

    def test_platform_owner_can_open_organization_edit_form(self):
        response = self.client.get(self.url)

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Customer contact email")

    def test_platform_owner_can_add_missing_contact_information(self):
        response = self.client.post(
            self.url,
            {
                "name": "Mbas Kitchen",
                "business_name": "Mbas Kitchen Restaurant",
                "email": "accounts@mbaskitchen.example",
                "phone_number": "+233200000000",
                "country_code": "GH",
                "timezone": "Africa/Accra",
            },
        )

        self.assertRedirects(
            response,
            reverse("platform_admin:organizations"),
        )

        self.organization.refresh_from_db()

        self.assertEqual(
            self.organization.email,
            "accounts@mbaskitchen.example",
        )
        self.assertEqual(
            self.organization.phone_number,
            "+233200000000",
        )
        self.assertEqual(self.organization.currency, "GHC")
        self.assertEqual(
            self.organization.status,
            Organization.Status.TRIAL,
        )

    def test_non_superuser_cannot_edit_organization(self):
        regular_user = User.objects.create_user(
            email="staff@example.test",
            password="TestPassword123!",
        )

        self.client.force_login(regular_user)

        response = self.client.get(self.url)

        self.assertEqual(response.status_code, 403)
