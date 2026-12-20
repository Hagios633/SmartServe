
from decimal import Decimal
from unittest.mock import patch

from django.test import TestCase
from django.utils import timezone

from apps.menu.models import (
    BranchMenuItem,
    MenuCategory,
    MenuItem,
)
from apps.orders.models import Order, Payment
from apps.restaurants.models import Branch, Organization
from apps.whatsapp.models import (
    WhatsAppConversation,
    WhatsAppIntegration,
)
from apps.whatsapp.conversation_service import (
    _parse_selection,
    process_incoming_message,
)


class WhatsAppConversationServiceTests(TestCase):
    def setUp(self):
        self.organization = Organization.objects.create(
            name="Conversation Test Restaurant",
            business_name="Conversation Test Restaurant",
            status=Organization.Status.ACTIVE,
            currency="GHS",
        )

        self.branch = Branch.objects.create(
            organization=self.organization,
            name="Main Branch",
            branch_code="MAIN",
            is_active=True,
        )

        self.integration = WhatsAppIntegration.objects.create(
            organization=self.organization,
            branch=self.branch,
            phone_number_id="123456789012345",
            business_account_id="123456789012345",
            display_phone_number="+233200000000",
            is_active=True,
        )

        self.category = MenuCategory.objects.create(
            organization=self.organization,
            name="Main Meals",
            is_active=True,
        )

        self.menu_item = MenuItem.objects.create(
            organization=self.organization,
            category=self.category,
            name="Jollof Rice",
            price=Decimal("50.00"),
            is_active=True,
        )

        self.sender_phone = "233241234567"

        self.send_patcher = patch(
            "apps.whatsapp.conversation_service.send_text_message"
        )
        self.mock_send = self.send_patcher.start()
        self.addCleanup(self.send_patcher.stop)

        self.mock_send.return_value = {
            "message_id": "wamid.test-message",
            "recipient": self.sender_phone,
        }

    def send_customer_message(self, message):
        return process_incoming_message(
            integration=self.integration,
            sender_phone=self.sender_phone,
            message_text=message,
            profile_name="Test Customer",
        )

    def get_conversation(self):
        return WhatsAppConversation.objects.get(
            integration=self.integration,
            customer_phone=self.sender_phone,
        )

    def start_order_until_cart(self, quantity="2"):
        self.send_customer_message("Hello")
        self.send_customer_message("1")
        self.send_customer_message("1")
        self.send_customer_message("1")  # Single package
        self.send_customer_message(quantity)

        return self.get_conversation()

    def test_first_message_displays_active_categories(self):
        self.send_customer_message("Hello")

        conversation = self.get_conversation()

        self.assertEqual(
            conversation.current_step,
            WhatsAppConversation.Step.CATEGORY,
        )
        self.assertEqual(conversation.profile_name, "Test Customer")
        self.mock_send.assert_called_once()

        self.assertIn(
            "Main Meals",
            self.mock_send.call_args.kwargs["message"],
        )

    def test_category_selection_displays_menu_items(self):
        self.send_customer_message("Hello")
        self.send_customer_message("1")

        conversation = self.get_conversation()

        self.assertEqual(
            conversation.current_step,
            WhatsAppConversation.Step.MENU_ITEM,
        )
        self.assertEqual(
            conversation.context["category_id"],
            self.category.pk,
        )

        self.assertIn(
            "Jollof Rice",
            self.mock_send.call_args.kwargs["message"],
        )

    def test_invalid_category_selection_does_not_advance(self):
        self.send_customer_message("Hello")
        self.send_customer_message("99")

        conversation = self.get_conversation()

        self.assertEqual(
            conversation.current_step,
            WhatsAppConversation.Step.CATEGORY,
        )
        self.assertNotIn("category_id", conversation.context)

    def test_menu_item_selection_requests_quantity(self):
        self.send_customer_message("Hello")
        self.send_customer_message("1")
        self.send_customer_message("1")

        conversation = self.get_conversation()

        self.assertEqual(
            conversation.current_step,
            WhatsAppConversation.Step.PACKAGE_SIZE,
        )
        self.assertEqual(
            conversation.context["current_item"]["menu_item_id"],
            self.menu_item.pk,
        )

    def test_invalid_quantity_does_not_add_cart_item(self):
        self.send_customer_message("Hello")
        self.send_customer_message("1")
        self.send_customer_message("1")
        self.send_customer_message("1")
        self.send_customer_message("0")

        conversation = self.get_conversation()

        self.assertEqual(
            conversation.current_step,
            WhatsAppConversation.Step.QUANTITY,
        )
        self.assertEqual(
            conversation.context.get("cart", []),
            [],
        )

    def test_valid_quantity_adds_item_to_cart(self):
        conversation = self.start_order_until_cart()

        self.assertEqual(
            conversation.current_step,
            WhatsAppConversation.Step.CART,
        )

        self.assertEqual(
            conversation.context["cart"],
            [
                {
                    "menu_item_id": self.menu_item.pk,
                    "package_size": "SINGLE",
                    "quantity": 2,
                    "modifier_option_ids": [],
                }
            ],
        )

        self.assertIn(
            "GHC 100.00",
            self.mock_send.call_args.kwargs["message"],
        )

    def test_branch_specific_price_is_used_in_cart_total(self):
        BranchMenuItem.objects.create(
            branch=self.branch,
            menu_item=self.menu_item,
            branch_price=Decimal("60.00"),
            branch_single_price=Decimal("60.00"),
            is_available=True,
        )

        conversation = self.start_order_until_cart()

        self.assertIn(
            "GHC 120.00",
            self.mock_send.call_args.kwargs["message"],
        )

    def test_unavailable_branch_item_is_not_displayed(self):
        BranchMenuItem.objects.create(
            branch=self.branch,
            menu_item=self.menu_item,
            branch_price=Decimal("60.00"),
            is_available=False,
        )

        self.send_customer_message("Hello")
        self.send_customer_message("1")

        self.assertIn(
            "no available items",
            self.mock_send.call_args.kwargs["message"].lower(),
        )

    def test_checkout_moves_to_order_type_selection(self):
        self.start_order_until_cart()
        self.send_customer_message("2")

        conversation = self.get_conversation()

        self.assertEqual(
            conversation.current_step,
            WhatsAppConversation.Step.ORDER_TYPE,
        )

    def test_takeaway_checkout_requests_customer_name(self):
        self.start_order_until_cart()
        self.send_customer_message("2")
        self.send_customer_message("1")

        conversation = self.get_conversation()

        self.assertEqual(
            conversation.current_step,
            WhatsAppConversation.Step.CUSTOMER_DETAILS,
        )
        self.assertEqual(
            conversation.context["order_type"],
            Order.OrderType.TAKEAWAY,
        )

    def test_delivery_checkout_requests_delivery_address(self):
        self.start_order_until_cart()
        self.send_customer_message("2")
        self.send_customer_message("2")
        self.send_customer_message("Ama Mensah")

        conversation = self.get_conversation()

        self.assertEqual(
            conversation.current_step,
            WhatsAppConversation.Step.DELIVERY_ADDRESS,
        )

    def test_dine_in_checkout_requests_table_number(self):
        self.start_order_until_cart()
        self.send_customer_message("2")
        self.send_customer_message("3")
        self.send_customer_message("Ama Mensah")

        conversation = self.get_conversation()

        self.assertEqual(
            conversation.current_step,
            WhatsAppConversation.Step.TABLE_NUMBER,
        )

    def test_successful_takeaway_order_uses_central_order_engine(self):
        self.start_order_until_cart()

        self.send_customer_message("2")
        self.send_customer_message("1")
        self.send_customer_message("Ama Mensah")

        conversation = self.get_conversation()

        self.assertEqual(
            conversation.current_step,
            WhatsAppConversation.Step.CONFIRMATION,
        )

        self.send_customer_message("1")

        conversation.refresh_from_db()

        self.assertEqual(
            conversation.status,
            WhatsAppConversation.Status.COMPLETED,
        )
        self.assertEqual(
            conversation.current_step,
            WhatsAppConversation.Step.COMPLETED,
        )

        self.assertIsNotNone(conversation.order_id)

        order = conversation.order

        self.assertEqual(order.channel, Order.Channel.WHATSAPP)
        self.assertEqual(order.order_type, Order.OrderType.TAKEAWAY)
        self.assertEqual(order.customer_name, "Ama Mensah")
        self.assertEqual(order.customer_phone, self.sender_phone)
        self.assertEqual(order.total_amount, Decimal("100.00"))
        self.assertEqual(order.status, Order.Status.PENDING)

        self.assertEqual(order.items.count(), 1)
        self.assertEqual(order.items.first().quantity, 2)

        self.assertFalse(
            Payment.objects.filter(order=order).exists()
        )

        self.assertIn(
            "submitted successfully",
            self.mock_send.call_args.kwargs["message"].lower(),
        )

    def test_delivery_order_saves_delivery_address(self):
        self.start_order_until_cart()

        self.send_customer_message("2")
        self.send_customer_message("2")
        self.send_customer_message("Ama Mensah")
        self.send_customer_message("12 Oxford Street, Accra")

        conversation = self.get_conversation()

        self.assertEqual(
            conversation.current_step,
            WhatsAppConversation.Step.CONFIRMATION,
        )

        self.send_customer_message("1")

        conversation.refresh_from_db()

        self.assertIsNotNone(conversation.order_id)
        self.assertEqual(
            conversation.order.order_type,
            Order.OrderType.DELIVERY,
        )
        self.assertEqual(
            conversation.order.delivery_address,
            "12 Oxford Street, Accra",
        )

    def test_dine_in_order_saves_table_number(self):
        self.start_order_until_cart()

        self.send_customer_message("2")
        self.send_customer_message("3")
        self.send_customer_message("Ama Mensah")
        self.send_customer_message("Table 5")

        self.send_customer_message("1")

        conversation = self.get_conversation()
        conversation.refresh_from_db()

        self.assertIsNotNone(conversation.order_id)
        self.assertEqual(
            conversation.order.order_type,
            Order.OrderType.DINE_IN,
        )
        self.assertEqual(
            conversation.order.table_number,
            "Table 5",
        )

    def test_customer_can_cancel_before_order_creation(self):
        self.start_order_until_cart()

        self.send_customer_message("2")
        self.send_customer_message("1")
        self.send_customer_message("Ama Mensah")
        self.send_customer_message("2")

        conversation = self.get_conversation()

        self.assertEqual(
            conversation.status,
            WhatsAppConversation.Status.CANCELLED,
        )
        self.assertIsNone(conversation.order_id)
        self.assertEqual(Order.objects.count(), 0)

    def test_confirmation_creates_only_one_order(self):
        self.start_order_until_cart()

        self.send_customer_message("2")
        self.send_customer_message("1")
        self.send_customer_message("Ama Mensah")
        self.send_customer_message("1")

        self.assertEqual(
            Order.objects.filter(
                channel=Order.Channel.WHATSAPP,
            ).count(),
            1,
        )

        conversation = self.get_conversation()
        original_order_id = conversation.order_id

        # A subsequent message starts a new conversation flow.
        self.send_customer_message("Hello")

        self.assertEqual(
            Order.objects.filter(
                channel=Order.Channel.WHATSAPP,
            ).count(),
            1,
        )

        conversation.refresh_from_db()

        self.assertIsNone(conversation.order_id)
        self.assertNotEqual(conversation.order_id, original_order_id)

    def test_empty_message_does_not_create_conversation(self):
        result = self.send_customer_message("   ")

        self.assertIsNone(result)

        self.assertFalse(
            WhatsAppConversation.objects.filter(
                integration=self.integration,
                customer_phone=self.sender_phone,
            ).exists()
        )

    def test_customer_service_message_is_sent_to_correct_recipient(self):
        self.send_customer_message("Hello")

        self.mock_send.assert_called_once()

        kwargs = self.mock_send.call_args.kwargs

        self.assertEqual(kwargs["integration"], self.integration)
        self.assertEqual(kwargs["recipient"], self.sender_phone)
        self.assertTrue(kwargs["message"])

        conversation = self.get_conversation()

        self.assertIsNotNone(conversation.last_inbound_at)
        self.assertIsNotNone(conversation.last_outbound_at)

    def test_completed_conversation_starts_new_flow_on_next_message(self):
        conversation = self.start_order_until_cart()

        conversation.status = WhatsAppConversation.Status.COMPLETED
        conversation.current_step = WhatsAppConversation.Step.COMPLETED
        conversation.completed_at = timezone.now()
        conversation.save()

        self.send_customer_message("Hello again")

        conversation.refresh_from_db()

        self.assertEqual(
            conversation.status,
            WhatsAppConversation.Status.ACTIVE,
        )
        self.assertEqual(
            conversation.current_step,
            WhatsAppConversation.Step.CATEGORY,
        )


class WhatsAppConversationSelectionTests(TestCase):
    def test_valid_single_selection(self):
        self.assertEqual(
            _parse_selection("2", 4),
            [2],
        )

    def test_valid_multiple_selections(self):
        self.assertEqual(
            _parse_selection("1, 3", 4),
            [1, 3],
        )

    def test_rejects_duplicate_selections(self):
        self.assertIsNone(
            _parse_selection("1,1", 4)
        )

    def test_rejects_out_of_range_selection(self):
        self.assertIsNone(
            _parse_selection("5", 4)
        )

    def test_rejects_non_numeric_selection(self):
        self.assertIsNone(
            _parse_selection("one", 4)
        )
