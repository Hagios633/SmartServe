from datetime import timedelta

from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils.text import slugify
from django.utils import timezone

from apps.platform_admin.models import OrganizationSubscription, SubscriptionPlan
from .models import Branch, Organization


@override_settings(SMARTSERVE_PUBLIC_BASE_URL="https://smartserve.example.com")
class PublicRestaurantDirectoryTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        now = timezone.now()
        cls.plan = SubscriptionPlan.objects.create(
            name="Public Directory Test Plan",
            code="public-directory-test-plan",
            has_qr_ordering=True,
        )

        cls.organization = Organization.objects.create(
            name="Naams Kitchen",
            business_name="Naams Kitchen Limited",
            status=Organization.Status.ACTIVE,
        )
        cls.other_organization = Organization.objects.create(
            name="Coastal Foods",
            status=Organization.Status.TRIAL,
        )
        cls.archived_organization = Organization.objects.create(
            name="Archived Restaurant",
            status=Organization.Status.ACTIVE,
            is_archived=True,
        )

        for organization in (
            cls.organization,
            cls.other_organization,
            cls.archived_organization,
        ):
            OrganizationSubscription.objects.create(
                organization=organization,
                plan=cls.plan,
                status=OrganizationSubscription.Status.ACTIVE,
                currency="GHS",
                starts_at=now,
                current_period_start=now,
                current_period_end=now + timedelta(days=30),
                is_current=True,
            )

        cls.accra = Branch.objects.create(
            organization=cls.organization,
            name="Accra Central",
            city="Accra",
            region="Greater Accra",
            is_active=True,
        )
        cls.kumasi = Branch.objects.create(
            organization=cls.organization,
            name="Kumasi Branch",
            city="Kumasi",
            region="Ashanti",
            is_active=True,
        )
        cls.inactive = Branch.objects.create(
            organization=cls.organization,
            name="Closed Branch",
            is_active=False,
        )
        cls.other_branch = Branch.objects.create(
            organization=cls.other_organization,
            name="Cape Coast Branch",
            city="Cape Coast",
            is_active=True,
        )
        cls.archived_branch = Branch.objects.create(
            organization=cls.archived_organization,
            name="Archived Branch",
            is_active=True,
        )

    def test_homepage_shows_one_directory_entry_per_available_restaurant(self):
        response = self.client.get(reverse("restaurants:home"))

        self.assertEqual(response.status_code, 200)
        restaurants = response.context["public_restaurants"]
        self.assertEqual(len(restaurants), 2)
        self.assertEqual(
            {entry["organization"].name for entry in restaurants},
            {"Naams Kitchen", "Coastal Foods"},
        )
        naams_entry = next(
            entry for entry in restaurants
            if entry["organization"] == self.organization
        )
        self.assertEqual(naams_entry["branch_count"], 2)
        self.assertNotIn(self.inactive, naams_entry["branches"])
        self.assertNotIn(self.archived_branch, [
            branch
            for entry in restaurants
            for branch in entry["branches"]
        ])

    def test_homepage_directory_links_to_restaurant_specific_page(self):
        response = self.client.get(reverse("restaurants:home"))
        entry = next(
            item for item in response.context["public_restaurants"]
            if item["organization"] == self.organization
        )

        self.assertEqual(
            entry["public_page_url"],
            reverse(
                "restaurants:public_organization",
                kwargs={"organization_id": self.organization.pk, "organization_slug": slugify(self.organization.name)},
            ),
        )

    def test_restaurant_page_shows_only_its_active_branches(self):
        response = self.client.get(
            reverse(
                "restaurants:public_organization",
                kwargs={"organization_id": self.organization.pk, "organization_slug": slugify(self.organization.name)},
            )
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Naams Kitchen")
        self.assertContains(response, "Accra Central")
        self.assertContains(response, "Kumasi Branch")
        self.assertNotContains(response, "Closed Branch")
        self.assertNotContains(response, "Cape Coast Branch")

        branches = response.context["public_order_branches"]
        self.assertEqual(len(branches), 2)
        for branch in branches:
            self.assertTrue(branch.customer_order_url.startswith(
                "https://smartserve.example.com/"
            ))
            self.assertIn(str(branch.public_order_token), branch.customer_order_url)
            self.assertTrue(branch.customer_qr_url.endswith(".png"))
            self.assertIn("download=1", branch.customer_qr_download_url)

    def test_archived_restaurant_page_is_not_public(self):
        response = self.client.get(
            reverse(
                "restaurants:public_organization",
                kwargs={"organization_id": self.archived_organization.pk, "organization_slug": slugify(self.archived_organization.name)},
            )
        )
        self.assertEqual(response.status_code, 404)

    def test_restaurant_page_is_hidden_when_subscription_expires(self):
        subscription = OrganizationSubscription.objects.get(
            organization=self.organization,
            is_current=True,
        )
        subscription.current_period_end = timezone.now() - timedelta(days=1)
        subscription.save(update_fields=["current_period_end"])

        response = self.client.get(
            reverse(
                "restaurants:public_organization",
                kwargs={"organization_id": self.organization.pk, "organization_slug": slugify(self.organization.name)},
            )
        )
        self.assertEqual(response.status_code, 404)

    def test_qr_image_download_is_branch_specific_and_downloadable(self):
        response = self.client.get(
            reverse(
                "restaurants:public_branch_qr",
                kwargs={"public_order_token": self.accra.public_order_token},
            ),
            {"download": "1"},
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response["Content-Type"], "image/png")
        self.assertIn("attachment;", response["Content-Disposition"])
        self.assertGreater(len(response.content), 100)

    def test_archived_branch_qr_is_not_public(self):
        response = self.client.get(
            reverse(
                "restaurants:public_branch_qr",
                kwargs={"public_order_token": self.archived_branch.public_order_token},
            )
        )
        self.assertEqual(response.status_code, 404)

    def test_inactive_branch_qr_is_not_public(self):
        response = self.client.get(
            reverse(
                "restaurants:public_branch_qr",
                kwargs={"public_order_token": self.inactive.public_order_token},
            )
        )
        self.assertEqual(response.status_code, 404)
