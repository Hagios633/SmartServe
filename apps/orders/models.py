from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.validators import MinValueValidator
from django.db import models
from django.db.models import Q


class Order(models.Model):
    """A customer order from any SmartServe ordering channel."""

    class Channel(models.TextChoices):
        WHATSAPP = "WHATSAPP", "WhatsApp"
        POS = "POS", "Cashier POS"
        QR = "QR", "QR ordering"

    class OrderType(models.TextChoices):
        DINE_IN = "DINE_IN", "Dine in"
        TAKEAWAY = "TAKEAWAY", "Takeaway"
        DELIVERY = "DELIVERY", "Delivery"

    class Status(models.TextChoices):
        PENDING = "PENDING", "Pending"
        ACCEPTED = "ACCEPTED", "Accepted"
        PREPARING = "PREPARING", "Preparing"
        READY = "READY", "Ready"
        COMPLETED = "COMPLETED", "Completed"
        CANCELLED = "CANCELLED", "Cancelled"
        REJECTED = "REJECTED", "Rejected"

    class PaymentStatus(models.TextChoices):
        UNPAID = "UNPAID", "Unpaid"
        PARTIALLY_PAID = "PARTIALLY_PAID", "Partially paid"
        PAID = "PAID", "Paid"
        REFUNDED = "REFUNDED", "Refunded"

    id = models.BigAutoField(primary_key=True)

    organization = models.ForeignKey(
        "restaurants.Organization",
        on_delete=models.PROTECT,
        related_name="orders",
    )

    branch = models.ForeignKey(
        "restaurants.Branch",
        on_delete=models.PROTECT,
        related_name="orders",
    )

    order_number = models.CharField(max_length=40)

    channel = models.CharField(
        max_length=20,
        choices=Channel.choices,
        db_index=True,
    )

    order_type = models.CharField(
        max_length=20,
        choices=OrderType.choices,
        default=OrderType.TAKEAWAY,
    )

    status = models.CharField(
        max_length=20,
        choices=Status.choices,
        default=Status.PENDING,
        db_index=True,
    )

    payment_status = models.CharField(
        max_length=20,
        choices=PaymentStatus.choices,
        default=PaymentStatus.UNPAID,
        db_index=True,
    )

    # Customer information is captured as a snapshot.
    customer_name = models.CharField(max_length=180, blank=True)
    customer_phone = models.CharField(max_length=30, blank=True)
    customer_email = models.EmailField(blank=True)

    # Delivery information.
    delivery_address = models.TextField(blank=True)
    delivery_notes = models.TextField(blank=True)
    table_number = models.CharField(max_length=30, blank=True)

    # Monetary snapshots. Amounts are stored in the order currency.
    currency = models.CharField(max_length=3, default="GHC")

    subtotal = models.DecimalField(
        max_digits=14,
        decimal_places=2,
        default=0,
        validators=[MinValueValidator(0)],
    )

    discount_amount = models.DecimalField(
        max_digits=14,
        decimal_places=2,
        default=0,
        validators=[MinValueValidator(0)],
    )

    tax_amount = models.DecimalField(
        max_digits=14,
        decimal_places=2,
        default=0,
        validators=[MinValueValidator(0)],
    )

    delivery_fee = models.DecimalField(
        max_digits=14,
        decimal_places=2,
        default=0,
        validators=[MinValueValidator(0)],
    )

    service_charge = models.DecimalField(
        max_digits=14,
        decimal_places=2,
        default=0,
        validators=[MinValueValidator(0)],
    )

    total_amount = models.DecimalField(
        max_digits=14,
        decimal_places=2,
        default=0,
        validators=[MinValueValidator(0)],
    )

    # External channel references and duplicate-submission protection.
    external_reference = models.CharField(
        max_length=150,
        blank=True,
    )

    idempotency_key = models.CharField(
        max_length=128,
        blank=True,
    )

    notes = models.TextField(blank=True)

    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="created_restaurant_orders",
    )

    accepted_at = models.DateTimeField(null=True, blank=True)
    preparing_at = models.DateTimeField(null=True, blank=True)
    ready_at = models.DateTimeField(null=True, blank=True)
    completed_at = models.DateTimeField(null=True, blank=True)
    cancelled_at = models.DateTimeField(null=True, blank=True)

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-created_at"]
        verbose_name = "Order"
        verbose_name_plural = "Orders"
        constraints = [
            models.UniqueConstraint(
                fields=["organization", "order_number"],
                name="unique_order_number_per_org",
            ),
            models.UniqueConstraint(
                fields=["organization", "idempotency_key"],
                condition=~Q(idempotency_key=""),
                name="unique_order_idempotency_per_org",
            ),
            models.CheckConstraint(
                condition=Q(subtotal__gte=0),
                name="order_subtotal_nonnegative",
            ),
            models.CheckConstraint(
                condition=Q(discount_amount__gte=0),
                name="order_discount_nonnegative",
            ),
            models.CheckConstraint(
                condition=Q(tax_amount__gte=0),
                name="order_tax_nonnegative",
            ),
            models.CheckConstraint(
                condition=Q(delivery_fee__gte=0),
                name="order_delivery_fee_nonnegative",
            ),
            models.CheckConstraint(
                condition=Q(service_charge__gte=0),
                name="order_service_charge_nonnegative",
            ),
            models.CheckConstraint(
                condition=Q(total_amount__gte=0),
                name="order_total_nonnegative",
            ),
        ]
        indexes = [
            models.Index(
                fields=["organization", "status", "-created_at"],
                name="order_org_status_date_idx",
            ),
            models.Index(
                fields=["branch", "status", "-created_at"],
                name="order_branch_status_idx",
            ),
            models.Index(
                fields=["organization", "-created_at"],
                name="order_org_date_idx",
            ),
        ]

    def clean(self):
        super().clean()

        if (
            self.organization_id
            and self.branch_id
            and self.branch.organization_id != self.organization_id
        ):
            raise ValidationError({
                "branch": (
                    "The order branch must belong to "
                    "the selected organization."
                )
            })

        if self.order_type == self.OrderType.DELIVERY:
            if not self.delivery_address.strip():
                raise ValidationError({
                    "delivery_address": (
                        "A delivery address is required for delivery orders."
                    )
                })

        if self.order_type == self.OrderType.DINE_IN:
            if not self.table_number.strip():
                raise ValidationError({
                    "table_number": (
                        "A table number is required for dine-in orders."
                    )
                })

    def __str__(self):
        return f"{self.order_number} - {self.get_status_display()}"


class OrderItem(models.Model):
    """A permanent snapshot of a product included in an order."""

    id = models.BigAutoField(primary_key=True)

    order = models.ForeignKey(
        Order,
        on_delete=models.CASCADE,
        related_name="items",
    )

    menu_item = models.ForeignKey(
        "menu.MenuItem",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="order_items",
    )

    # Snapshots preserve order history even if the menu changes.
    product_name = models.CharField(max_length=180)
    product_sku = models.CharField(max_length=60, blank=True)

    package_size = models.CharField(
        max_length=10,
        choices=[
            ("", "Not applicable"),
            ("SINGLE", "Single"),
            ("MEDIUM", "Medium"),
            ("FAMILY", "Family"),
        ],
        default="SINGLE",
        blank=True,
    )

    unit_price = models.DecimalField(
        max_digits=14,
        decimal_places=2,
        validators=[MinValueValidator(0)],
    )

    quantity = models.PositiveIntegerField(
        validators=[MinValueValidator(1)],
    )

    modifiers_total = models.DecimalField(
        max_digits=14,
        decimal_places=2,
        default=0,
        validators=[MinValueValidator(0)],
    )

    line_total = models.DecimalField(
        max_digits=14,
        decimal_places=2,
        validators=[MinValueValidator(0)],
    )

    special_instructions = models.TextField(blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["id"]
        verbose_name = "Order item"
        verbose_name_plural = "Order items"
        constraints = [
            models.CheckConstraint(
                condition=Q(quantity__gte=1),
                name="order_item_quantity_positive",
            ),
            models.CheckConstraint(
                condition=Q(unit_price__gte=0),
                name="order_item_unit_price_nonnegative",
            ),
            models.CheckConstraint(
                condition=Q(modifiers_total__gte=0),
                name="order_item_modifiers_nonnegative",
            ),
            models.CheckConstraint(
                condition=Q(line_total__gte=0),
                name="order_item_line_total_nonnegative",
            ),
        ]

    def clean(self):
        super().clean()

        if (
            self.order_id
            and self.menu_item_id
            and self.order.organization_id
            != self.menu_item.organization_id
        ):
            raise ValidationError({
                "menu_item": (
                    "The menu item must belong to "
                    "the same organization as the order."
                )
            })

    def __str__(self):
        return f"{self.product_name} x {self.quantity}"


class OrderItemModifier(models.Model):
    """Snapshots of customer-selected options on an order item."""

    id = models.BigAutoField(primary_key=True)

    order_item = models.ForeignKey(
        OrderItem,
        on_delete=models.CASCADE,
        related_name="selected_modifiers",
    )

    modifier_option = models.ForeignKey(
        "menu.ModifierOption",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="order_item_selections",
    )

    modifier_name = models.CharField(max_length=120)
    option_name = models.CharField(max_length=120)

    price_adjustment = models.DecimalField(
        max_digits=14,
        decimal_places=2,
        default=0,
        validators=[MinValueValidator(0)],
    )

    class Meta:
        ordering = ["id"]
        verbose_name = "Order item modifier"
        verbose_name_plural = "Order item modifiers"
        constraints = [
            models.CheckConstraint(
                condition=Q(price_adjustment__gte=0),
                name="order_modifier_price_nonnegative",
            ),
        ]

    def clean(self):
        super().clean()

        if (
            self.order_item_id
            and self.modifier_option_id
            and self.order_item.order.organization_id
            != self.modifier_option.modifier_group.organization_id
        ):
            raise ValidationError({
                "modifier_option": (
                    "The selected modifier must belong "
                    "to the same organization as the order."
                )
            })

    def __str__(self):
        return f"{self.modifier_name}: {self.option_name}"


class OrderStatusHistory(models.Model):
    """An auditable record of every order status transition."""

    id = models.BigAutoField(primary_key=True)

    order = models.ForeignKey(
        Order,
        on_delete=models.CASCADE,
        related_name="status_history",
    )

    previous_status = models.CharField(
        max_length=20,
        blank=True,
        choices=Order.Status.choices,
    )

    new_status = models.CharField(
        max_length=20,
        choices=Order.Status.choices,
    )

    note = models.TextField(blank=True)

    changed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="restaurant_order_status_changes",
    )

    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["created_at", "id"]
        verbose_name = "Order status history"
        verbose_name_plural = "Order status histories"
        indexes = [
            models.Index(
                fields=["order", "created_at"],
                name="order_history_date_idx",
            ),
        ]

    def __str__(self):
        return f"{self.order.order_number}: {self.new_status}"


class Payment(models.Model):
    """A payment attempt or payment transaction for an order."""

    class Method(models.TextChoices):
        CASH = "CASH", "Cash"
        MOBILE_MONEY = "MOBILE_MONEY", "Mobile money"
        CARD = "CARD", "Card"
        BANK_TRANSFER = "BANK_TRANSFER", "Bank transfer"
        OTHER = "OTHER", "Other"

    class Provider(models.TextChoices):
        NONE = "NONE", "None"
        MANUAL = "MANUAL", "Manual"
        PAYSTACK = "PAYSTACK", "Paystack"
        HUBTEL = "HUBTEL", "Hubtel"
        OTHER = "OTHER", "Other"

    class Status(models.TextChoices):
        PENDING = "PENDING", "Pending"
        PROCESSING = "PROCESSING", "Processing"
        SUCCESSFUL = "SUCCESSFUL", "Successful"
        FAILED = "FAILED", "Failed"
        CANCELLED = "CANCELLED", "Cancelled"
        REFUNDED = "REFUNDED", "Refunded"

    id = models.BigAutoField(primary_key=True)

    order = models.ForeignKey(
        Order,
        on_delete=models.PROTECT,
        related_name="payments",
    )

    method = models.CharField(
        max_length=20,
        choices=Method.choices,
    )

    provider = models.CharField(
        max_length=20,
        choices=Provider.choices,
        default=Provider.NONE,
    )

    status = models.CharField(
        max_length=20,
        choices=Status.choices,
        default=Status.PENDING,
        db_index=True,
    )

    amount = models.DecimalField(
        max_digits=14,
        decimal_places=2,
        validators=[MinValueValidator(0)],
    )

    currency = models.CharField(max_length=3, default="GHC")

    provider_reference = models.CharField(
        max_length=180,
        blank=True,
    )

    idempotency_key = models.CharField(
        max_length=128,
        blank=True,
    )

    verified_at = models.DateTimeField(null=True, blank=True)

    received_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="received_restaurant_payments",
    )

    failure_reason = models.TextField(blank=True)
    metadata = models.JSONField(default=dict, blank=True)

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-created_at"]
        verbose_name = "Payment"
        verbose_name_plural = "Payments"
        constraints = [
            models.CheckConstraint(
                condition=Q(amount__gte=0),
                name="payment_amount_nonnegative",
            ),
            models.UniqueConstraint(
                fields=["provider", "provider_reference"],
                condition=~Q(provider_reference=""),
                name="unique_payment_provider_reference",
            ),
            models.UniqueConstraint(
                fields=["order", "idempotency_key"],
                condition=~Q(idempotency_key=""),
                name="unique_payment_idempotency_per_order",
            ),
        ]
        indexes = [
            models.Index(
                fields=["order", "status"],
                name="payment_order_status_idx",
            ),
        ]

    def __str__(self):
        return (
            f"{self.order.order_number} - "
            f"{self.amount} {self.currency} - "
            f"{self.get_status_display()}"
        )


class OrderNotification(models.Model):
    """A durable customer notification waiting to be delivered."""

    class Event(models.TextChoices):
        ORDER_RECEIVED = "ORDER_RECEIVED", "Order received"
        ORDER_ACCEPTED = "ORDER_ACCEPTED", "Order accepted"
        ORDER_PREPARING = "ORDER_PREPARING", "Order being prepared"
        ORDER_READY = "ORDER_READY", "Order ready"
        ORDER_COMPLETED = "ORDER_COMPLETED", "Order completed"
        ORDER_CANCELLED = "ORDER_CANCELLED", "Order cancelled"
        ORDER_REJECTED = "ORDER_REJECTED", "Order rejected"

    class Channel(models.TextChoices):
        EMAIL = "EMAIL", "Email"
        WHATSAPP = "WHATSAPP", "WhatsApp"
        SMS = "SMS", "SMS"

    class Status(models.TextChoices):
        QUEUED = "QUEUED", "Queued"
        PROCESSING = "PROCESSING", "Processing"
        SENT = "SENT", "Sent"
        FAILED = "FAILED", "Failed"

    id = models.BigAutoField(primary_key=True)

    order = models.ForeignKey(
        Order,
        on_delete=models.CASCADE,
        related_name="notifications",
    )

    event = models.CharField(
        max_length=30,
        choices=Event.choices,
    )

    channel = models.CharField(
        max_length=20,
        choices=Channel.choices,
        default=Channel.EMAIL,
    )

    status = models.CharField(
        max_length=20,
        choices=Status.choices,
        default=Status.QUEUED,
        db_index=True,
    )

    recipient = models.CharField(max_length=254)

    subject = models.CharField(max_length=200, blank=True)

    message = models.TextField()

    payload = models.JSONField(default=dict, blank=True)

    attempts = models.PositiveIntegerField(default=0)

    last_attempt_at = models.DateTimeField(null=True, blank=True)

    next_attempt_at = models.DateTimeField(null=True, blank=True)

    sent_at = models.DateTimeField(null=True, blank=True)

    last_error = models.TextField(blank=True)

    provider_reference = models.CharField(max_length=180, blank=True)

    created_at = models.DateTimeField(auto_now_add=True)

    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["created_at", "id"]
        verbose_name = "Order notification"
        verbose_name_plural = "Order notifications"
        constraints = [
            models.UniqueConstraint(
                fields=["order", "event", "channel"],
                name="unique_order_notification_event_channel",
            ),
        ]
        indexes = [
            models.Index(
                fields=["status", "next_attempt_at", "created_at"],
                name="order_notif_queue_idx",
            ),
            models.Index(
                fields=["order", "created_at"],
                name="order_notif_date_idx",
            ),
        ]

    def __str__(self):
        return (
            f"{self.order.order_number} - "
            f"{self.get_event_display()} - "
            f"{self.get_status_display()}"
        )





class StaffNotification(models.Model):
    """A durable internal alert requiring restaurant staff attention."""
    id = models.BigAutoField(primary_key=True)

    class Event(models.TextChoices):
        CUSTOMER_CANCELLATION_REQUEST = (
            "CUSTOMER_CANCELLATION_REQUEST",
            "Customer cancellation request",
        )

    class Status(models.TextChoices):
        OPEN = "OPEN", "Open"
        ACKNOWLEDGED = "ACKNOWLEDGED", "Acknowledged"
        RESOLVED = "RESOLVED", "Resolved"

    organization = models.ForeignKey(
        "restaurants.Organization",
        on_delete=models.CASCADE,
        related_name="staff_notifications",
    )
    branch = models.ForeignKey(
        "restaurants.Branch",
        on_delete=models.CASCADE,
        related_name="staff_notifications",
    )
    order = models.ForeignKey(
        Order,
        on_delete=models.CASCADE,
        related_name="staff_notifications",
    )
    event = models.CharField(max_length=40, choices=Event.choices)
    title = models.CharField(max_length=180)
    message = models.TextField()
    status = models.CharField(
        max_length=20,
        choices=Status.choices,
        default=Status.OPEN,
        db_index=True,
    )
    acknowledged_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="acknowledged_smartserve_notifications",
    )
    acknowledged_at = models.DateTimeField(null=True, blank=True)
    resolved_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="resolved_smartserve_notifications",
    )
    resolved_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-created_at", "-id"]
        verbose_name = "Staff notification"
        verbose_name_plural = "Staff notifications"
        constraints = [
            models.UniqueConstraint(
                fields=["order", "event"],
                name="stf_notif_order_event_uniq",
            ),
        ]
        indexes = [
            models.Index(
                fields=["organization", "status", "-created_at"],
                name="stf_notif_org_status_idx",
            ),
            models.Index(
                fields=["branch", "status", "-created_at"],
                name="stf_notif_branch_status_idx",
            ),
        ]

    def __str__(self):
        return f"{self.title} - {self.order.order_number}"
