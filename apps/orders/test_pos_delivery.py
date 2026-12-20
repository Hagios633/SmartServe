from decimal import Decimal
import json

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse

from apps.menu.models import MenuCategory, MenuItem
from apps.orders.forms import POSCheckoutForm
from apps.orders.models import Order
from apps.restaurants.models import Branch, Membership, Organization


User = get_user_model()


class POSDeliveryCheckoutTests(TestCase):
    def setUp(self):
        self.owner = User.objects.create_user(
            email="delivery-owner@smartserve.test",
            password="TestPassword123!",
        )
        self.organization = Organization.objects.create(
            name="Delivery Test Restaurant",
            business_name="Delivery Test Restaurant",
        )
        self.branch = Branch.objects.create(
            organization=self.organization,
            name="Main Branch",
            branch_code="MAIN-DEL",
        )
        Membership.objects.create(
            user=self.owner,
            organization=self.organization,
            branch=None,
            role=Membership.Role.OWNER,
        )
        self.category = MenuCategory.objects.create(
            organization=self.organization,
            name="Meals",
        )
        self.menu_item = MenuItem.objects.create(
            organization=self.organization,
            category=self.category,
            name="Jollof Rice",
            sku="DEL-JOLLOF-001",
            price=Decimal("50.00"),
        )
        self.client.force_login(self.owner)

    def test_delivery_checkout_requires_a_delivery_address(self):
        form = POSCheckoutForm(
            data={
                "branch": self.branch.pk,
                "order_type": "DELIVERY",
                "delivery_address": "   ",
            },
            branches=Branch.objects.filter(pk=self.branch.pk),
        )

        self.assertFalse(form.is_valid())
        self.assertIn("delivery_address", form.errors)

    def test_delivery_checkout_records_food_payment_without_delivery_fee(self):
        response = self.client.post(
            reverse(
                "orders:pos_checkout",
                args=[self.organization.pk],
            ),
            {
                "branch": self.branch.pk,
                "order_type": "DELIVERY",
                "customer_name": "Delivery Customer",
                "customer_phone": "0240000000",
                "delivery_address": "12 Example Road, Accra",
                "delivery_notes": "Call on arrival.",
                "table_number": "",
                "notes": "",
                "idempotency_key": "a" * 32,
                "cart_items": json.dumps([
                    {
                        "menu_item_id": self.menu_item.pk,
                        "quantity": 2,
                        "modifier_option_ids": [],
                        "special_instructions": "",
                    }
                ]),
            },
        )

        self.assertEqual(response.status_code, 302)
        order = Order.objects.get(
            organization=self.organization,
            channel=Order.Channel.POS,
        )
        self.assertEqual(order.order_type, Order.OrderType.DELIVERY)
        self.assertEqual(order.delivery_address, "12 Example Road, Accra")
        self.assertEqual(order.delivery_notes, "Call on arrival.")
        self.assertEqual(order.total_amount, Decimal("100.00"))
        self.assertEqual(order.delivery_fee, Decimal("0.00"))
        self.assertEqual(order.payment_status, Order.PaymentStatus.PAID)

    def test_ready_order_can_be_completed_and_appears_in_history(self):
        order = Order.objects.create(
            organization=self.organization,
            branch=self.branch,
            order_number="SS-DEL-COMPLETE-001",
            channel=Order.Channel.POS,
            order_type=Order.OrderType.DELIVERY,
            status=Order.Status.READY,
            payment_status=Order.PaymentStatus.PAID,
            delivery_address="12 Example Road, Accra",
            subtotal=Decimal("100.00"),
            total_amount=Decimal("100.00"),
            created_by=self.owner,
        )

        response = self.client.post(
            reverse(
                "orders:kitchen_update_status",
                args=[self.organization.pk, order.pk],
            ),
            {"status": Order.Status.COMPLETED},
        )

        self.assertEqual(response.status_code, 302)
        order.refresh_from_db()
        self.assertEqual(order.status, Order.Status.COMPLETED)

        history_response = self.client.get(
            reverse(
                "orders:completed_orders",
                args=[self.organization.pk],
            )
        )
        self.assertEqual(history_response.status_code, 200)
        self.assertContains(history_response, "Completed orders")
        self.assertContains(history_response, "12 Example Road, Accra")
