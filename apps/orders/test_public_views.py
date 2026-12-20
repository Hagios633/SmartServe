
import json
import uuid
from decimal import Decimal
from datetime import timedelta

from django.utils import timezone

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse

from apps.menu.models import (
    BranchMenuItem,
    MenuCategory,
    MenuItem,
)
from apps.orders.models import Order
from apps.restaurants.models import Branch, Organization
from apps.platform_admin.models import OrganizationSubscription, SubscriptionPlan


User = get_user_model()


class QRPublicOrderingTests(TestCase):
    def setUp(self):
        self.organization = Organization.objects.create(
            name="SmartServe QR Test Restaurant",
            business_name="SmartServe QR Test Restaurant",
        )

        now = timezone.now()
        plan = SubscriptionPlan.objects.create(
            name="QR Test Plan",
            code="qr-test-plan",
            has_qr_ordering=True,
        )
        OrganizationSubscription.objects.create(
            organization=self.organization,
            plan=plan,
            status=OrganizationSubscription.Status.ACTIVE,
            currency="GHS",
            starts_at=now,
            current_period_start=now,
            current_period_end=now + timedelta(days=30),
            is_current=True,
        )

        self.branch = Branch.objects.create(
            organization=self.organization,
            name="Main Branch",
            branch_code="MAIN",
        )

        self.category = MenuCategory.objects.create(
            organization=self.organization,
            name="Main Meals",
        )

        self.menu_item = MenuItem.objects.create(
            organization=self.organization,
            category=self.category,
            name="Jollof Rice",
            sku="QR-JOLLOF-001",
            price=Decimal("50.00"),
        )

        self.menu_url = reverse(
            "orders:qr_menu",
            kwargs={
                "public_order_token": self.branch.public_order_token,
            },
        )

    def valid_order_data(self, **overrides):
        data = {
            "idempotency_key": uuid.uuid4().hex,
            "order_type": Order.OrderType.TAKEAWAY,
            "customer_name": "Test Customer",
            "customer_phone": "0240000000",
            "customer_email": "customer@example.com",
            "table_number": "",
            "delivery_address": "",
            "delivery_notes": "",
            "notes": "QR test order",
            "cart": json.dumps([
                {
                    "menu_item_id": self.menu_item.pk,
                    "quantity": 1,
                }
            ]),
        }

        data.update(overrides)
        return data

    def test_public_menu_is_accessible_without_login(self):
        response = self.client.get(self.menu_url)

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Jollof Rice")
        self.assertContains(response, "SmartServe QR Test Restaurant")
        self.assertFalse(response.wsgi_request.user.is_authenticated)

    def test_expired_subscription_blocks_direct_qr_ordering_url(self):
        subscription = OrganizationSubscription.objects.get(
            organization=self.organization,
            is_current=True,
        )
        subscription.current_period_end = timezone.now() - timedelta(days=1)
        subscription.save(update_fields=["current_period_end"])

        response = self.client.get(self.menu_url)

        self.assertEqual(response.status_code, 403)
        self.assertTemplateUsed(response, "orders/subscription_restricted.html")
        self.assertEqual(Order.objects.count(), 0)

    def test_archived_organization_blocks_direct_qr_ordering_url(self):
        self.organization.is_archived = True
        self.organization.save(update_fields=["is_archived"])

        response = self.client.get(self.menu_url)

        self.assertEqual(response.status_code, 404)

    def test_invalid_branch_token_returns_404(self):
        response = self.client.get(
            reverse(
                "orders:qr_menu",
                kwargs={"public_order_token": uuid.uuid4()},
            )
        )

        self.assertEqual(response.status_code, 404)

    def test_inactive_branch_is_not_publicly_accessible(self):
        self.branch.is_active = False
        self.branch.save(update_fields=["is_active"])

        response = self.client.get(self.menu_url)

        self.assertEqual(response.status_code, 404)

    def test_public_menu_shows_unavailable_branch_items_as_sold_out(self):
        BranchMenuItem.objects.create(
            branch=self.branch,
            menu_item=self.menu_item,
            is_available=False,
        )

        response = self.client.get(self.menu_url)

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Jollof Rice")
        self.assertContains(response, "SOLD OUT")
        self.assertContains(response, 'data-available="false"')
        self.assertContains(response, "Sold out")


    def test_customer_can_place_qr_order_without_login(self):
        response = self.client.post(
            self.menu_url,
            data=self.valid_order_data(),
        )

        self.assertEqual(response.status_code, 302)

        order = Order.objects.get(
            organization=self.organization,
            branch=self.branch,
            channel=Order.Channel.QR,
        )

        self.assertEqual(order.order_type, Order.OrderType.TAKEAWAY)
        self.assertEqual(order.customer_name, "Test Customer")
        self.assertEqual(order.customer_phone, "0240000000")
        self.assertEqual(order.created_by, None)
        self.assertEqual(order.total_amount, Decimal("50.00"))
        self.assertEqual(order.items.count(), 1)

    def test_qr_order_uses_database_price_not_submitted_price(self):
        cart = json.dumps([
            {
                "menu_item_id": self.menu_item.pk,
                "quantity": 2,
                "unit_price": "0.01",
            }
        ])

        response = self.client.post(
            self.menu_url,
            data=self.valid_order_data(cart=cart),
        )

        self.assertEqual(response.status_code, 302)

        order = Order.objects.get(channel=Order.Channel.QR)

        self.assertEqual(order.subtotal, Decimal("100.00"))
        self.assertEqual(order.total_amount, Decimal("100.00"))
        self.assertEqual(
            order.items.get().unit_price,
            Decimal("50.00"),
        )

    def test_invalid_cart_does_not_create_order(self):
        cart = json.dumps([
            {
                "menu_item_id": 999999,
                "quantity": 1,
            }
        ])

        response = self.client.post(
            self.menu_url,
            data=self.valid_order_data(cart=cart),
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            Order.objects.filter(channel=Order.Channel.QR).count(),
            0,
        )

    def test_missing_customer_name_does_not_create_order(self):
        response = self.client.post(
            self.menu_url,
            data=self.valid_order_data(customer_name=""),
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Please enter your name.")
        self.assertEqual(Order.objects.count(), 0)

    def test_invalid_idempotency_key_does_not_create_order(self):
        response = self.client.post(
            self.menu_url,
            data=self.valid_order_data(idempotency_key="invalid-key"),
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "ordering session expired")
        self.assertEqual(Order.objects.count(), 0)

    def test_delivery_order_requires_delivery_address(self):
        response = self.client.post(
            self.menu_url,
            data=self.valid_order_data(
                order_type=Order.OrderType.DELIVERY,
                delivery_address="",
            ),
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(
            response,
            "Please enter your delivery address.",
        )
        self.assertEqual(Order.objects.count(), 0)

    def test_dine_in_order_requires_table_number(self):
        response = self.client.post(
            self.menu_url,
            data=self.valid_order_data(
                order_type=Order.OrderType.DINE_IN,
                table_number="",
            ),
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(
            response,
            "Please enter your table number.",
        )
        self.assertEqual(Order.objects.count(), 0)

    def test_customer_can_open_valid_order_confirmation(self):
        response = self.client.post(
            self.menu_url,
            data=self.valid_order_data(),
        )

        self.assertEqual(response.status_code, 302)

        confirmation_response = self.client.get(
            response["Location"],
        )

        self.assertEqual(confirmation_response.status_code, 200)
        self.assertContains(
            confirmation_response,
            "Test Customer",
        )

    def test_invalid_confirmation_token_returns_404(self):
        response = self.client.get(
            reverse(
                "orders:qr_order_confirmation",
                kwargs={"confirmation_token": "invalid-token"},
            )
        )

        self.assertEqual(response.status_code, 404)
