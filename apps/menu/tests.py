from decimal import Decimal

from django.contrib.auth import get_user_model
from django.test import TestCase

from apps.menu import services
from apps.menu.models import BranchMenuItem, MenuCategory, MenuItem
from apps.restaurants.models import Branch, Membership, Organization


User = get_user_model()


class MenuServiceTests(TestCase):
    def setUp(self):
        self.owner = User.objects.create_user(
            email="menu-owner@smartserve.test",
            password="TestPassword123!",
        )
        self.organization = Organization.objects.create(
            name="Menu Test Restaurant",
        )
        self.first_branch = Branch.objects.create(
            organization=self.organization,
            name="Ashaiman Branch",
            branch_code="ASH",
        )
        self.second_branch = Branch.objects.create(
            organization=self.organization,
            name="Kumasi Branch",
            branch_code="KSI",
        )
        Membership.objects.create(
            user=self.owner,
            organization=self.organization,
            branch=None,
            role=Membership.Role.OWNER,
        )
        self.category = MenuCategory.objects.create(
            organization=self.organization,
            name="Main Meals",
        )

    def create_item(self):
        return services.create_menu_item(
            user=self.owner,
            organization_id=self.organization.pk,
            category_id=self.category.pk,
            name="Jollof Rice",
            single_price=Decimal("50.00"),
            medium_price=Decimal("80.00"),
            family_price=Decimal("120.00"),
            description="Test menu item",
            sku="JOLLOF-TEST",
        )

    def test_menu_item_can_be_created_with_package_prices(self):
        item = self.create_item()

        self.assertEqual(item.organization_id, self.organization.pk)
        self.assertEqual(item.category_id, self.category.pk)
        self.assertEqual(item.price, Decimal("50.00"))
        self.assertEqual(item.single_price, Decimal("50.00"))
        self.assertEqual(item.medium_price, Decimal("80.00"))
        self.assertEqual(item.family_price, Decimal("120.00"))
        self.assertTrue(item.is_active)

    def test_menu_item_can_be_edited_without_losing_package_prices(self):
        item = self.create_item()

        services.update_menu_item(
            user=self.owner,
            organization_id=self.organization.pk,
            menu_item_id=item.pk,
            category_id=self.category.pk,
            name="Jollof Rice with Chicken",
            single_price=Decimal("60.00"),
            medium_price=Decimal("90.00"),
            family_price=Decimal("140.00"),
            description="Updated description",
            sku="JOLLOF-CHICKEN",
            image_url="https://images.example.test/jollof.png",
            preparation_time_minutes=20,
            sort_order=3,
            is_active=True,
        )
        item.refresh_from_db()

        self.assertEqual(item.name, "Jollof Rice with Chicken")
        self.assertEqual(item.price, Decimal("60.00"))
        self.assertEqual(item.single_price, Decimal("60.00"))
        self.assertEqual(item.medium_price, Decimal("90.00"))
        self.assertEqual(item.family_price, Decimal("140.00"))
        self.assertEqual(item.description, "Updated description")
        self.assertEqual(item.sku, "JOLLOF-CHICKEN")
        self.assertEqual(
            item.image_url,
            "https://images.example.test/jollof.png",
        )
        self.assertEqual(item.preparation_time_minutes, 20)
        self.assertEqual(item.sort_order, 3)

    def test_branch_availability_change_is_limited_to_selected_branch(self):
        item = self.create_item()

        branch_item = services.set_branch_item_availability(
            user=self.owner,
            organization_id=self.organization.pk,
            branch_id=self.first_branch.pk,
            menu_item_id=item.pk,
            is_available=False,
        )

        self.assertFalse(branch_item.is_available)
        self.assertTrue(
            BranchMenuItem.objects.filter(
                branch=self.first_branch,
                menu_item=item,
                is_available=False,
            ).exists()
        )
        self.assertFalse(
            BranchMenuItem.objects.filter(
                branch=self.second_branch,
                menu_item=item,
            ).exists()
        )

    def test_branch_package_prices_do_not_change_other_branches(self):
        item = self.create_item()

        branch_item = services.set_branch_item_package_prices(
            user=self.owner,
            organization_id=self.organization.pk,
            branch_id=self.first_branch.pk,
            menu_item_id=item.pk,
            branch_single_price=Decimal("55.00"),
            branch_medium_price=Decimal("85.00"),
            branch_family_price=Decimal("130.00"),
        )

        self.assertEqual(
            branch_item.effective_package_price("SINGLE"),
            Decimal("55.00"),
        )
        self.assertEqual(
            branch_item.effective_package_price("MEDIUM"),
            Decimal("85.00"),
        )
        self.assertEqual(
            branch_item.effective_package_price("FAMILY"),
            Decimal("130.00"),
        )
        self.assertFalse(
            BranchMenuItem.objects.filter(
                branch=self.second_branch,
                menu_item=item,
            ).exists()
        )

    def test_same_menu_item_name_is_allowed_in_another_organization(self):
        item = self.create_item()
        other_organization = Organization.objects.create(
            name="Independent Restaurant",
        )
        other_category = MenuCategory.objects.create(
            organization=other_organization,
            name="Main Meals",
        )

        other_item = services.create_menu_item(
            user=self.create_other_owner(other_organization),
            organization_id=other_organization.pk,
            category_id=other_category.pk,
            name=item.name,
            single_price=Decimal("45.00"),
            medium_price=Decimal("70.00"),
            family_price=Decimal("110.00"),
        )

        self.assertNotEqual(item.organization_id, other_item.organization_id)
        self.assertEqual(item.name, other_item.name)

    def create_other_owner(self, organization):
        user = User.objects.create_user(
            email="other-owner@smartserve.test",
            password="TestPassword123!",
        )
        Membership.objects.create(
            user=user,
            organization=organization,
            branch=None,
            role=Membership.Role.OWNER,
        )
        return user
