
from django.urls import path

from . import public_views, views, payment_views

app_name = "orders"

urlpatterns = [
    # Point of Sale
    path(
        "organizations/<str:organization_id>/pos/",
        views.pos_terminal,
        name="pos_terminal",
    ),
    path(
        "organizations/<str:organization_id>/pos/checkout/",
        views.pos_checkout,
        name="pos_checkout",
    ),
    path(
        "organizations/<str:organization_id>/pos/receipts/<str:order_id>/",
        views.pos_receipt,
        name="pos_receipt",
    ),

    # Staff QR payment management
    path(
        "organizations/<str:organization_id>/payments/qr/",
        payment_views.qr_payment_queue,
        name="qr_payment_queue",
    ),
    path(
        "organizations/<str:organization_id>/payments/qr/<str:order_id>/record/",
        payment_views.qr_record_payment,
        name="qr_record_payment",
    ),
    # Kitchen Display System
    path(
        "organizations/<str:organization_id>/kitchen/",
        views.kitchen_display,
        name="kitchen_display",
    ),
    path(
        "organizations/<str:organization_id>/orders/completed/",
        views.completed_orders,
        name="completed_orders",
    ),
    path(
        "organizations/<str:organization_id>/kitchen/orders/<str:order_id>/status/",
        views.kitchen_update_status,
        name="kitchen_update_status",
    ),

    # Public customer QR ordering
    path(
        "order/<uuid:public_order_token>/",
        public_views.qr_menu,
        name="qr_menu",
    ),
    path(
        "order/confirmation/<str:confirmation_token>/",
        public_views.qr_order_confirmation,
        name="qr_order_confirmation",
    ),
]
