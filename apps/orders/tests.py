
from decimal import Decimal

from django.contrib.auth import get_user_model
from django.test import TestCase

from apps.menu.models import (
    BranchMenuItem,
    MenuCategory,
    MenuItem,
    MenuItemModifierGroup,
    ModifierGroup,
    ModifierOption,
)
from apps.orders.models import (
    Order,
    OrderItem,
    OrderNotification,
    OrderStatusHistory,
    Payment,
)
from apps.orders.services import (
    OrderServiceError,
    change_order_status,
    create_order,
    record_cash_payment,
    record_payment,
    verify_payment,
)
from apps.restaurants.models import (
    Branch,
    Membership,
    Organization,
)


User = get_user_model()


class OrderServiceTests(TestCase):
    def setUp(self):
        self.owner = User.objects.create_user(
            email="owner@smartserve.test",
            password="TestPassword123!",
        )

        self.organization = Organization.objects.create(
            name="SmartServe Test Restaurant",
            business_name="SmartServe Test Restaurant",
        )

        self.branch = Branch.objects.create(
            organization=self.organization,
            name="Main Branch",
            branch_code="MAIN",
        )

        self.membership = Membership.objects.create(
            user=self.owner,
            organization=self.organization,
            branch=None,
            role=Membership.Role.OWNER,
        )

        self.category = MenuCategory.objects.create(
            organization=self.organization,
            name="Main Meals",
        )

        self.menu_item = MenuItem.objects.create(
            organization=self.organization,
            category=self.category,
            name="Jollof Rice",
            sku="JOLLOF-001",
            price=Decimal("50.00"),
        )

    def create_test_order(self, **overrides):
        data = {
            "organization_id": self.organization.pk,
            "branch_id": self.branch.pk,
            "channel": Order.Channel.POS,
            "order_type": Order.OrderType.TAKEAWAY,
            "items": [
                {
                    "menu_item_id": self.menu_item.pk,
                    "quantity": 2,
                }
            ],
            "idempotency_key": "test-order-001",
            "created_by": self.owner,
        }
        data.update(overrides)
        return create_order(**data)

    def test_create_order_calculates_price_from_database(self):
        order = self.create_test_order()

        self.assertEqual(order.subtotal, Decimal("100.00"))
        self.assertEqual(order.total_amount, Decimal("100.00"))
        self.assertEqual(order.status, Order.Status.PENDING)

        item = order.items.get()

        self.assertEqual(item.product_name, "Jollof Rice")
        self.assertEqual(item.unit_price, Decimal("50.00"))
        self.assertEqual(item.quantity, 2)
        self.assertEqual(item.line_total, Decimal("100.00"))

    def test_delivery_order_keeps_delivery_fee_separate_from_food_total(self):
        order = self.create_test_order(
            order_type=Order.OrderType.DELIVERY,
            delivery_address="12 Example Road, Accra",
            delivery_notes="Call on arrival.",
        )

        self.assertEqual(order.order_type, Order.OrderType.DELIVERY)
        self.assertEqual(order.delivery_address, "12 Example Road, Accra")
        self.assertEqual(order.delivery_notes, "Call on arrival.")
        self.assertEqual(order.delivery_fee, Decimal("0.00"))
        self.assertEqual(order.total_amount, Decimal("100.00"))

    def test_order_creation_records_initial_status_history(self):
        order = self.create_test_order()

        history = OrderStatusHistory.objects.filter(order=order)

        self.assertEqual(history.count(), 1)
        self.assertEqual(
            history.first().new_status,
            Order.Status.PENDING,
        )

    def test_order_idempotency_returns_existing_order(self):
        first_order = self.create_test_order()
        second_order = self.create_test_order()

        self.assertEqual(first_order.pk, second_order.pk)
        self.assertEqual(Order.objects.count(), 1)

    def test_order_creation_queues_customer_email_notification(self):
        order = self.create_test_order(
            customer_email="customer@smartserve.test",
        )

        notification = OrderNotification.objects.get(
            order=order,
            event=OrderNotification.Event.ORDER_RECEIVED,
            channel=OrderNotification.Channel.EMAIL,
        )

        self.assertEqual(
            notification.recipient,
            "customer@smartserve.test",
        )
        self.assertEqual(
            notification.status,
            OrderNotification.Status.QUEUED,
        )
        self.assertGreater(len(notification.subject), 0)
        self.assertGreater(len(notification.message), 0)

    def test_order_status_change_queues_customer_email_notification(self):
        order = self.create_test_order(
            customer_email="customer@smartserve.test",
        )

        change_order_status(
            order_id=order.pk,
            organization_id=self.organization.pk,
            new_status=Order.Status.ACCEPTED,
            changed_by=self.owner,
        )

        notification = OrderNotification.objects.get(
            order=order,
            event=OrderNotification.Event.ORDER_ACCEPTED,
            channel=OrderNotification.Channel.EMAIL,
        )

        self.assertEqual(
            notification.recipient,
            "customer@smartserve.test",
        )
        self.assertEqual(
            notification.status,
            OrderNotification.Status.QUEUED,
        )

    def test_repeated_order_submission_does_not_duplicate_received_notification(self):
        first_order = self.create_test_order(
            customer_email="customer@smartserve.test",
        )

        second_order = self.create_test_order(
            customer_email="customer@smartserve.test",
        )

        self.assertEqual(first_order.pk, second_order.pk)

        notifications = OrderNotification.objects.filter(
            order=first_order,
            event=OrderNotification.Event.ORDER_RECEIVED,
            channel=OrderNotification.Channel.EMAIL,
        )

        self.assertEqual(notifications.count(), 1)

    def test_failed_order_creation_does_not_leave_notification(self):
        with self.assertRaises(OrderServiceError):
            self.create_test_order(
                customer_email="customer@smartserve.test",
                idempotency_key="failed-notification-order",
                items=[
                    {
                        "menu_item_id": 999999,
                        "quantity": 1,
                    }
                ],
            )

        self.assertEqual(Order.objects.count(), 0)
        self.assertEqual(OrderNotification.objects.count(), 0)

    def test_pos_order_requires_authorized_membership(self):
        another_user = User.objects.create_user(
            email="unauthorized@smartserve.test",
            password="TestPassword123!",
        )

        with self.assertRaises(OrderServiceError):
            self.create_test_order(created_by=another_user)

        self.assertEqual(Order.objects.count(), 0)

    def test_order_cannot_use_another_organizations_branch(self):
        other_organization = Organization.objects.create(
            name="Another Restaurant",
        )

        other_branch = Branch.objects.create(
            organization=other_organization,
            name="Other Branch",
        )

        with self.assertRaises(OrderServiceError):
            self.create_test_order(
                branch_id=other_branch.pk,
                idempotency_key="cross-tenant-order",
            )

        self.assertEqual(Order.objects.count(), 0)

    def test_unavailable_branch_menu_item_is_rejected(self):
        BranchMenuItem.objects.create(
            branch=self.branch,
            menu_item=self.menu_item,
            is_available=False,
        )

        with self.assertRaises(OrderServiceError):
            self.create_test_order(
                idempotency_key="unavailable-item-order",
            )

        self.assertEqual(Order.objects.count(), 0)

    def test_branch_specific_price_is_used(self):
        BranchMenuItem.objects.create(
            branch=self.branch,
            menu_item=self.menu_item,
            branch_price=Decimal("65.00"),
            is_available=True,
        )

        order = self.create_test_order(
            idempotency_key="branch-price-order",
        )

        self.assertEqual(order.subtotal, Decimal("130.00"))
        self.assertEqual(
            order.items.get().unit_price,
            Decimal("65.00"),
        )


    def test_fixed_package_replaces_base_price(self):
        group = ModifierGroup.objects.create(
            organization=self.organization,
            name="Waakye Packages",
            min_selections=1,
            max_selections=1,
            pricing_type=ModifierGroup.PricingType.FIXED_PRICE,
        )

        package = ModifierOption.objects.create(
            modifier_group=group,
            name="Medium",
            price_adjustment=Decimal("80.00"),
        )

        MenuItemModifierGroup.objects.create(
            menu_item=self.menu_item,
            modifier_group=group,
        )

        order = self.create_test_order(
            items=[
                {
                    "menu_item_id": self.menu_item.pk,
                    "quantity": 2,
                    "modifier_option_ids": [package.pk],
                }
            ]
        )

        item = order.items.get()

        self.assertEqual(item.unit_price, Decimal("80.00"))
        self.assertEqual(item.modifiers_total, Decimal("0.00"))
        self.assertEqual(item.line_total, Decimal("160.00"))
        self.assertEqual(order.total_amount, Decimal("160.00"))

    def test_fixed_package_and_add_on_are_calculated_together(self):
        package_group = ModifierGroup.objects.create(
            organization=self.organization,
            name="Waakye Packages",
            min_selections=1,
            max_selections=1,
            pricing_type=ModifierGroup.PricingType.FIXED_PRICE,
        )

        package = ModifierOption.objects.create(
            modifier_group=package_group,
            name="Family",
            price_adjustment=Decimal("150.00"),
        )

        add_on_group = ModifierGroup.objects.create(
            organization=self.organization,
            name="Extras",
            min_selections=0,
            max_selections=3,
            pricing_type=ModifierGroup.PricingType.ADD_ON,
        )

        extra_fish = ModifierOption.objects.create(
            modifier_group=add_on_group,
            name="Extra Fish",
            price_adjustment=Decimal("20.00"),
        )

        MenuItemModifierGroup.objects.create(
            menu_item=self.menu_item,
            modifier_group=package_group,
        )

        MenuItemModifierGroup.objects.create(
            menu_item=self.menu_item,
            modifier_group=add_on_group,
        )

        order = self.create_test_order(
            items=[
                {
                    "menu_item_id": self.menu_item.pk,
                    "quantity": 1,
                    "modifier_option_ids": [
                        package.pk,
                        extra_fish.pk,
                    ],
                }
            ]
        )

        item = order.items.get()

        self.assertEqual(item.unit_price, Decimal("150.00"))
        self.assertEqual(item.modifiers_total, Decimal("20.00"))
        self.assertEqual(item.line_total, Decimal("170.00"))
        self.assertEqual(order.total_amount, Decimal("170.00"))

    def test_fixed_package_selection_is_required(self):
        group = ModifierGroup.objects.create(
            organization=self.organization,
            name="Required Packages",
            min_selections=1,
            max_selections=1,
            pricing_type=ModifierGroup.PricingType.FIXED_PRICE,
        )

        ModifierOption.objects.create(
            modifier_group=group,
            name="Single",
            price_adjustment=Decimal("50.00"),
        )

        MenuItemModifierGroup.objects.create(
            menu_item=self.menu_item,
            modifier_group=group,
        )

        with self.assertRaises(OrderServiceError):
            self.create_test_order(
                items=[
                    {
                        "menu_item_id": self.menu_item.pk,
                        "quantity": 1,
                        "modifier_option_ids": [],
                    }
                ]
            )

        self.assertEqual(Order.objects.count(), 0)

    def test_multiple_fixed_package_selections_are_rejected(self):
        group = ModifierGroup.objects.create(
            organization=self.organization,
            name="Waakye Packages",
            min_selections=1,
            max_selections=1,
            pricing_type=ModifierGroup.PricingType.FIXED_PRICE,
        )

        single = ModifierOption.objects.create(
            modifier_group=group,
            name="Single",
            price_adjustment=Decimal("50.00"),
        )

        medium = ModifierOption.objects.create(
            modifier_group=group,
            name="Medium",
            price_adjustment=Decimal("80.00"),
        )

        MenuItemModifierGroup.objects.create(
            menu_item=self.menu_item,
            modifier_group=group,
        )

        with self.assertRaises(OrderServiceError):
            self.create_test_order(
                items=[
                    {
                        "menu_item_id": self.menu_item.pk,
                        "quantity": 1,
                        "modifier_option_ids": [
                            single.pk,
                            medium.pk,
                        ],
                    }
                ]
            )

        self.assertEqual(Order.objects.count(), 0)

    def test_multiple_fixed_price_groups_on_one_item_are_rejected(self):
        first_group = ModifierGroup.objects.create(
            organization=self.organization,
            name="Package Group One",
            min_selections=1,
            max_selections=1,
            pricing_type=ModifierGroup.PricingType.FIXED_PRICE,
        )

        second_group = ModifierGroup.objects.create(
            organization=self.organization,
            name="Package Group Two",
            min_selections=1,
            max_selections=1,
            pricing_type=ModifierGroup.PricingType.FIXED_PRICE,
        )

        first_option = ModifierOption.objects.create(
            modifier_group=first_group,
            name="Single",
            price_adjustment=Decimal("50.00"),
        )

        second_option = ModifierOption.objects.create(
            modifier_group=second_group,
            name="Family",
            price_adjustment=Decimal("150.00"),
        )

        MenuItemModifierGroup.objects.create(
            menu_item=self.menu_item,
            modifier_group=first_group,
        )

        MenuItemModifierGroup.objects.create(
            menu_item=self.menu_item,
            modifier_group=second_group,
        )

        with self.assertRaises(OrderServiceError):
            self.create_test_order(
                items=[
                    {
                        "menu_item_id": self.menu_item.pk,
                        "quantity": 1,
                        "modifier_option_ids": [
                            first_option.pk,
                            second_option.pk,
                        ],
                    }
                ]
            )

        self.assertEqual(Order.objects.count(), 0)

    def test_modifier_price_is_included_in_order_total(self):
        group = ModifierGroup.objects.create(
            organization=self.organization,
            name="Extras",
            min_selections=1,
            max_selections=1,
        )

        option = ModifierOption.objects.create(
            modifier_group=group,
            name="Extra Chicken",
            price_adjustment=Decimal("15.00"),
        )

        MenuItemModifierGroup.objects.create(
            menu_item=self.menu_item,
            modifier_group=group,
        )

        order = self.create_test_order(
            idempotency_key="modifier-order",
            items=[
                {
                    "menu_item_id": self.menu_item.pk,
                    "quantity": 2,
                    "modifier_option_ids": [option.pk],
                }
            ],
        )

        item = order.items.get()

        self.assertEqual(item.unit_price, Decimal("50.00"))
        self.assertEqual(item.modifiers_total, Decimal("15.00"))
        self.assertEqual(item.line_total, Decimal("130.00"))
        self.assertEqual(order.total_amount, Decimal("130.00"))

    def test_required_modifier_selection_is_enforced(self):
        group = ModifierGroup.objects.create(
            organization=self.organization,
            name="Required Extras",
            min_selections=1,
            max_selections=1,
        )

        ModifierOption.objects.create(
            modifier_group=group,
            name="Extra Sauce",
            price_adjustment=Decimal("5.00"),
        )

        MenuItemModifierGroup.objects.create(
            menu_item=self.menu_item,
            modifier_group=group,
        )

        with self.assertRaises(OrderServiceError):
            self.create_test_order(
                idempotency_key="missing-modifier-order",
            )

        self.assertEqual(Order.objects.count(), 0)

    def test_invalid_modifier_from_another_menu_item_is_rejected(self):
        group = ModifierGroup.objects.create(
            organization=self.organization,
            name="Other Item Extras",
            min_selections=0,
            max_selections=1,
        )

        option = ModifierOption.objects.create(
            modifier_group=group,
            name="Extra Cheese",
            price_adjustment=Decimal("8.00"),
        )

        with self.assertRaises(OrderServiceError):
            self.create_test_order(
                idempotency_key="invalid-modifier-order",
                items=[
                    {
                        "menu_item_id": self.menu_item.pk,
                        "quantity": 1,
                        "modifier_option_ids": [option.pk],
                    }
                ],
            )

        self.assertEqual(Order.objects.count(), 0)

    def test_invalid_order_item_rolls_back_order_creation(self):
        with self.assertRaises(OrderServiceError):
            self.create_test_order(
                idempotency_key="invalid-item-order",
                items=[
                    {
                        "menu_item_id": 999999,
                        "quantity": 1,
                    }
                ],
            )

        self.assertEqual(Order.objects.count(), 0)
        self.assertEqual(OrderItem.objects.count(), 0)

    def test_order_status_transition_records_history(self):
        order = self.create_test_order()

        change_order_status(
            order_id=order.pk,
            organization_id=self.organization.pk,
            new_status=Order.Status.ACCEPTED,
            changed_by=self.owner,
        )

        order.refresh_from_db()

        self.assertEqual(order.status, Order.Status.ACCEPTED)
        self.assertEqual(
            OrderStatusHistory.objects.filter(order=order).count(),
            2,
        )

    def test_invalid_order_status_transition_is_rejected(self):
        order = self.create_test_order()

        with self.assertRaises(OrderServiceError):
            change_order_status(
                order_id=order.pk,
                organization_id=self.organization.pk,
                new_status=Order.Status.COMPLETED,
                changed_by=self.owner,
            )

        order.refresh_from_db()

        self.assertEqual(order.status, Order.Status.PENDING)

    def test_order_cannot_be_completed_before_full_payment(self):
        order = self.create_test_order()

        change_order_status(
            order_id=order.pk,
            organization_id=self.organization.pk,
            new_status=Order.Status.ACCEPTED,
            changed_by=self.owner,
        )

        change_order_status(
            order_id=order.pk,
            organization_id=self.organization.pk,
            new_status=Order.Status.PREPARING,
            changed_by=self.owner,
        )

        change_order_status(
            order_id=order.pk,
            organization_id=self.organization.pk,
            new_status=Order.Status.READY,
            changed_by=self.owner,
        )

        with self.assertRaises(OrderServiceError):
            change_order_status(
                order_id=order.pk,
                organization_id=self.organization.pk,
                new_status=Order.Status.COMPLETED,
                changed_by=self.owner,
            )

    def test_cash_payment_marks_order_as_paid(self):
        order = self.create_test_order()

        payment = record_cash_payment(
            order_id=order.pk,
            organization_id=self.organization.pk,
            amount=Decimal("100.00"),
            received_by=self.owner,
            idempotency_key="cash-payment-001",
        )

        order.refresh_from_db()

        self.assertEqual(payment.status, Payment.Status.SUCCESSFUL)
        self.assertEqual(payment.method, Payment.Method.CASH)
        self.assertEqual(order.payment_status, Order.PaymentStatus.PAID)

    def test_cash_payment_requires_authorized_staff(self):
        order = self.create_test_order()

        unauthorized_user = User.objects.create_user(
            email="cashier-unauthorized@smartserve.test",
            password="TestPassword123!",
        )

        with self.assertRaises(OrderServiceError):
            record_cash_payment(
                order_id=order.pk,
                organization_id=self.organization.pk,
                amount=Decimal("100.00"),
                received_by=unauthorized_user,
                idempotency_key="unauthorized-cash-payment",
            )

        self.assertEqual(Payment.objects.count(), 0)

    def test_gateway_payment_starts_as_pending(self):
        order = self.create_test_order()

        payment = record_payment(
            order_id=order.pk,
            organization_id=self.organization.pk,
            method=Payment.Method.MOBILE_MONEY,
            amount=Decimal("100.00"),
            provider=Payment.Provider.PAYSTACK,
            provider_reference="paystack-test-001",
            idempotency_key="gateway-payment-001",
            received_by=self.owner,
        )

        self.assertEqual(payment.status, Payment.Status.PENDING)

        order.refresh_from_db()

        self.assertEqual(
            order.payment_status,
            Order.PaymentStatus.UNPAID,
        )

    def test_gateway_payment_rejects_wrong_reference(self):
        order = self.create_test_order()

        payment = record_payment(
            order_id=order.pk,
            organization_id=self.organization.pk,
            method=Payment.Method.MOBILE_MONEY,
            amount=Decimal("100.00"),
            provider=Payment.Provider.PAYSTACK,
            provider_reference="paystack-reference-002",
            idempotency_key="gateway-payment-002",
            received_by=self.owner,
        )

        with self.assertRaises(OrderServiceError):
            verify_payment(
                payment_id=payment.pk,
                organization_id=self.organization.pk,
                verified_provider_reference="wrong-reference",
                verified_amount=Decimal("100.00"),
                verified_currency="GHS",
            )

        payment.refresh_from_db()

        self.assertEqual(payment.status, Payment.Status.PENDING)

    def test_gateway_payment_rejects_wrong_amount(self):
        order = self.create_test_order()

        payment = record_payment(
            order_id=order.pk,
            organization_id=self.organization.pk,
            method=Payment.Method.MOBILE_MONEY,
            amount=Decimal("100.00"),
            provider=Payment.Provider.PAYSTACK,
            provider_reference="paystack-reference-003",
            idempotency_key="gateway-payment-003",
            received_by=self.owner,
        )

        with self.assertRaises(OrderServiceError):
            verify_payment(
                payment_id=payment.pk,
                organization_id=self.organization.pk,
                verified_provider_reference="paystack-reference-003",
                verified_amount=Decimal("50.00"),
                verified_currency="GHS",
            )

        payment.refresh_from_db()

        self.assertEqual(payment.status, Payment.Status.PENDING)

    def test_valid_gateway_verification_marks_order_as_paid(self):
        order = self.create_test_order()

        payment = record_payment(
            order_id=order.pk,
            organization_id=self.organization.pk,
            method=Payment.Method.MOBILE_MONEY,
            amount=Decimal("100.00"),
            provider=Payment.Provider.PAYSTACK,
            provider_reference="paystack-reference-004",
            idempotency_key="gateway-payment-004",
            received_by=self.owner,
        )

        verified_payment = verify_payment(
            payment_id=payment.pk,
            organization_id=self.organization.pk,
            verified_provider_reference="paystack-reference-004",
            verified_amount=Decimal("100.00"),
            verified_currency="GHS",
        )

        order.refresh_from_db()

        self.assertEqual(
            verified_payment.status,
            Payment.Status.SUCCESSFUL,
        )
        self.assertEqual(
            order.payment_status,
            Order.PaymentStatus.PAID,
        )

    def test_unpriced_menu_item_is_rejected_before_order_creation(self):
        self.menu_item.price = Decimal("0.00")
        self.menu_item.single_price = Decimal("0.00")
        self.menu_item.medium_price = Decimal("0.00")
        self.menu_item.family_price = Decimal("0.00")
        self.menu_item.save()

        with self.assertRaisesRegex(
            OrderServiceError,
            "has not been assigned a selling price",
        ):
            self.create_test_order(
                idempotency_key="unpriced-menu-item-order",
            )

        self.assertEqual(Order.objects.count(), 0)
        self.assertEqual(OrderItem.objects.count(), 0)
