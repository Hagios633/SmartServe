from django.core.exceptions import ValidationError
from django.db import models
from django.utils import timezone

from apps.restaurants.models import Branch, Organization


class WhatsAppIntegration(models.Model):
    """
    Connects a restaurant branch to a WhatsApp Business phone number.

    Access tokens and application secrets are deliberately not stored
    in this model.
    """

    organization = models.ForeignKey(
        Organization,
        on_delete=models.CASCADE,
        related_name="whatsapp_integrations",
    )

    branch = models.ForeignKey(
        Branch,
        on_delete=models.CASCADE,
        related_name="whatsapp_integrations",
    )

    phone_number_id = models.CharField(
        max_length=100,
        unique=True,
    )

    business_account_id = models.CharField(
        max_length=100,
        blank=True,
    )

    display_phone_number = models.CharField(
        max_length=30,
        blank=True,
    )

    is_active = models.BooleanField(
        default=True,
    )

    created_at = models.DateTimeField(
        auto_now_add=True,
    )

    updated_at = models.DateTimeField(
        auto_now=True,
    )

    class Meta:
        ordering = ["organization__name", "branch__name"]
        verbose_name = "WhatsApp Integration"
        verbose_name_plural = "WhatsApp Integrations"

    def clean(self):
        super().clean()

        if (
            self.branch_id
            and self.organization_id
            and self.branch.organization_id != self.organization_id
        ):
            raise ValidationError(
                {
                    "branch": (
                        "The selected branch does not belong "
                        "to this organization."
                    )
                }
            )

    def __str__(self):
        return (
            f"{self.organization.name} - "
            f"{self.branch.name} - "
            f"{self.phone_number_id}"
        )


class WhatsAppMessage(models.Model):
    """
    Stores incoming WhatsApp messages received through Meta webhooks.

    message_id is globally unique to prevent duplicate processing
    when Meta retries webhook deliveries.
    """

    class Status(models.TextChoices):
        RECEIVED = "RECEIVED", "Received"
        PROCESSING = "PROCESSING", "Processing"
        PROCESSED = "PROCESSED", "Processed"
        FAILED = "FAILED", "Failed"

    integration = models.ForeignKey(
        WhatsAppIntegration,
        on_delete=models.PROTECT,
        related_name="messages",
    )

    message_id = models.CharField(
        max_length=255,
        unique=True,
    )

    sender_phone = models.CharField(
        max_length=30,
    )

    profile_name = models.CharField(
        max_length=255,
        blank=True,
    )

    message_type = models.CharField(
        max_length=32,
        default="unknown",
    )

    text_body = models.TextField(
        blank=True,
    )

    whatsapp_timestamp = models.DateTimeField(
        null=True,
        blank=True,
    )

    payload = models.JSONField(
        default=dict,
        blank=True,
    )

    status = models.CharField(
        max_length=20,
        choices=Status.choices,
        default=Status.RECEIVED,
    )

    received_at = models.DateTimeField(
        default=timezone.now,
    )

    processed_at = models.DateTimeField(
        null=True,
        blank=True,
    )

    class Meta:
        ordering = ["-received_at"]
        indexes = [
            models.Index(
                fields=["integration", "status", "received_at"],
                name="wa_msg_integration_status_idx",
            ),
            models.Index(
                fields=["sender_phone", "received_at"],
                name="wa_msg_sender_received_idx",
            ),
        ]
        verbose_name = "WhatsApp Message"
        verbose_name_plural = "WhatsApp Messages"

    def __str__(self):
        return (
            f"{self.sender_phone} - "
            f"{self.message_type} - "
            f"{self.message_id}"
        )

class WhatsAppConversation(models.Model):
    """
    Persistent ordering conversation between a customer and a
    restaurant's WhatsApp Business integration.

    Conversation data is stored independently of individual webhook
    messages so customers can resume an unfinished order.
    """

    class Status(models.TextChoices):
        ACTIVE = "ACTIVE", "Active"
        COMPLETED = "COMPLETED", "Completed"
        CANCELLED = "CANCELLED", "Cancelled"
        EXPIRED = "EXPIRED", "Expired"

    class Step(models.TextChoices):
        START = "START", "Start"
        CATEGORY = "CATEGORY", "Category selection"
        MENU_ITEM = "MENU_ITEM", "Menu item selection"
        PACKAGE_SIZE = "PACKAGE_SIZE", "Package size selection"
        MODIFIERS = "MODIFIERS", "Modifier selection"
        QUANTITY = "QUANTITY", "Quantity selection"
        CART = "CART", "Cart review"
        ORDER_TYPE = "ORDER_TYPE", "Order type"
        CUSTOMER_DETAILS = "CUSTOMER_DETAILS", "Customer details"
        DELIVERY_ADDRESS = "DELIVERY_ADDRESS", "Delivery address"
        TABLE_NUMBER = "TABLE_NUMBER", "Table number"
        CONFIRMATION = "CONFIRMATION", "Order confirmation"
        COMPLETED = "COMPLETED", "Completed"

    integration = models.ForeignKey(
        WhatsAppIntegration,
        on_delete=models.CASCADE,
        related_name="conversations",
    )

    customer_phone = models.CharField(max_length=20)

    profile_name = models.CharField(
        max_length=180,
        blank=True,
    )

    status = models.CharField(
        max_length=20,
        choices=Status.choices,
        default=Status.ACTIVE,
        db_index=True,
    )

    current_step = models.CharField(
        max_length=30,
        choices=Step.choices,
        default=Step.START,
    )

    # Stores the customer's cart, selections and checkout progress.
    # Prices must always be recalculated from the database before
    # an order is created.
    context = models.JSONField(default=dict, blank=True)

    # The most recent inbound customer message determines whether
    # free-form WhatsApp replies are still permitted by Meta.
    last_inbound_at = models.DateTimeField(
        null=True,
        blank=True,
    )

    last_outbound_at = models.DateTimeField(
        null=True,
        blank=True,
    )

    # Application-level conversation expiry. This is separate from
    # Meta's 24-hour customer-service messaging window.
    expires_at = models.DateTimeField(
        null=True,
        blank=True,
        db_index=True,
    )

    completed_at = models.DateTimeField(
        null=True,
        blank=True,
    )

    order = models.ForeignKey(
        "orders.Order",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="whatsapp_conversations",
    )

    created_at = models.DateTimeField(auto_now_add=True)

    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-updated_at"]
        constraints = [
            models.UniqueConstraint(
                fields=["integration", "customer_phone"],
                name="unique_whatsapp_customer_conversation",
            ),
        ]
        indexes = [
            models.Index(
                fields=["integration", "status"],
                name="wa_conv_integ_status_idx",
            ),
            models.Index(
                fields=["status", "expires_at"],
                name="wa_conv_status_exp_idx",
            ),
        ]

    def __str__(self):
        return (
            f"{self.integration} - "
            f"{self.customer_phone} ({self.status})"
        )


class WhatsAppOutboundMessage(models.Model):
    """
    Durable outbound reply generated from one inbound WhatsApp message.

    The OneToOneField guarantees that one inbound Meta message cannot
    create multiple independent conversational replies.
    """

    class Status(models.TextChoices):
        QUEUED = "QUEUED", "Queued"
        PROCESSING = "PROCESSING", "Processing"
        SENT = "SENT", "Sent"
        FAILED = "FAILED", "Failed"
        SUPPRESSED = "SUPPRESSED", "Suppressed"

    inbound_message = models.OneToOneField(
        WhatsAppMessage,
        on_delete=models.CASCADE,
        related_name="outbound_reply",
    )

    integration = models.ForeignKey(
        WhatsAppIntegration,
        on_delete=models.PROTECT,
        related_name="outbound_messages",
    )

    recipient = models.CharField(max_length=30)

    message = models.TextField()

    status = models.CharField(
        max_length=20,
        choices=Status.choices,
        default=Status.QUEUED,
    )

    attempts = models.PositiveIntegerField(default=0)

    last_attempt_at = models.DateTimeField(
        null=True,
        blank=True,
    )

    next_attempt_at = models.DateTimeField(default=timezone.now)

    sent_at = models.DateTimeField(
        null=True,
        blank=True,
    )

    provider_message_id = models.CharField(
        max_length=255,
        blank=True,
    )

    last_error = models.TextField(blank=True)

    created_at = models.DateTimeField(auto_now_add=True)

    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["created_at"]
        indexes = [
            models.Index(
                fields=["status", "next_attempt_at"],
                name="wa_out_status_next_idx",
            ),
            models.Index(
                fields=["integration", "status"],
                name="wa_out_integ_status_idx",
            ),
        ]
        verbose_name = "WhatsApp Outbound Message"
        verbose_name_plural = "WhatsApp Outbound Messages"

    def __str__(self):
        return f"{self.recipient} - {self.status}"
