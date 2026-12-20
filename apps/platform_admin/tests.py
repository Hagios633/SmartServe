import hashlib
import hmac

from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.test import SimpleTestCase, TestCase, override_settings
from django.urls import reverse

from apps.restaurants.models import Membership, Organization

from .models import (
    OrganizationSubscription,
    SubscriptionPayment,
    SubscriptionPlan,
    SubscriptionPlanPrice,
    SubscriptionPurchaseIntent,
    SubscriptionChangeHistory,
)

from .paystack import (
    validate_successful_purchase_intent,
    validate_successful_transaction,
    verify_webhook_signature,
)


class PaystackSecurityTests(SimpleTestCase):

    @override_settings(PAYSTACK_SECRET_KEY="sk_test_smartserve")
    def test_valid_webhook_signature_is_accepted(self):
        body = b'{"event":"charge.success"}'

        signature = hmac.new(
            b"sk_test_smartserve",
            body,
            hashlib.sha512,
        ).hexdigest()

        self.assertTrue(
            verify_webhook_signature(body, signature)
        )

    @override_settings(PAYSTACK_SECRET_KEY="sk_test_smartserve")
    def test_invalid_webhook_signature_is_rejected(self):
        self.assertFalse(
            verify_webhook_signature(b"{}", "invalid")
        )

    def setUp(self):
        organization = SimpleNamespace(
            email="owner@example.com"
        )

        plan = SimpleNamespace(
            name="Professional"
        )

        self.payment = SimpleNamespace(
            gateway_reference="SS-10-reference",
            amount=Decimal("150.00"),
            currency="GHS",
            subscription=SimpleNamespace(
                organization=organization,
                plan=plan,
            ),
        )

    def test_matching_successful_transaction_is_accepted(self):
        validate_successful_transaction(
            {
                "status": "success",
                "reference": "SS-10-reference",
                "amount": 15000,
                "currency": "GHS",
                "customer": {
                    "email": "owner@example.com",
                },
            },
            self.payment,
        )

    def test_amount_mismatch_is_rejected(self):
        with self.assertRaises(ValidationError):
            validate_successful_transaction(
                {
                    "status": "success",
                    "reference": "SS-10-reference",
                    "amount": 10000,
                    "currency": "GHS",
                    "customer": {
                        "email": "owner@example.com",
                    },
                },
                self.payment,
            )

    def test_currency_mismatch_is_rejected(self):
        with self.assertRaises(ValidationError):
            validate_successful_transaction(
                {
                    "status": "success",
                    "reference": "SS-10-reference",
                    "amount": 15000,
                    "currency": "NGN",
                    "customer": {
                        "email": "owner@example.com",
                    },
                },
                self.payment,
            )


class PaystackPurchaseIntentTests(SimpleTestCase):

    def setUp(self):
        self.intent = SimpleNamespace(
            gateway_reference="SS-purchase-reference",
            amount=Decimal("249.00"),
            currency="GHS",
            email="buyer@example.com",
        )

    def test_purchase_intent_requires_matching_reference_amount_currency_and_email(
        self,
    ):
        validate_successful_purchase_intent(
            {
                "status": "success",
                "reference": "SS-purchase-reference",
                "amount": 24900,
                "currency": "GHS",
                "customer": {
                    "email": "buyer@example.com",
                },
            },
            self.intent,
        )

    def test_purchase_intent_rejects_wrong_customer_email(self):
        with self.assertRaises(ValidationError):
            validate_successful_purchase_intent(
                {
                    "status": "success",
                    "reference": "SS-purchase-reference",
                    "amount": 24900,
                    "currency": "GHS",
                    "customer": {
                        "email": "attacker@example.com",
                    },
                },
                self.intent,
            )


class PublicSubscriptionCheckoutTests(TestCase):

    def setUp(self):
        self.plan = SubscriptionPlan.objects.create(
            name="Professional",
            code="professional-test",
            is_active=True,
        )

        SubscriptionPlanPrice.objects.create(
            plan=self.plan,
            currency="GHS",
            monthly_price=Decimal("150.00"),
            annual_price=Decimal("1500.00"),
        )

    @patch(
        "apps.platform_admin.public_views.initialize_transaction",
        return_value={
            "authorization_url": (
                "https://checkout.paystack.com/test-checkout"
            ),
            "access_code": "test-access-code",
        },
    )
    def test_customer_account_is_not_created_before_payment_verification(
        self,
        initialize,
    ):
        response = self.client.post(
            reverse("subscription_purchase"),
            {
                "organization_name": "Test Restaurant",
                "business_name": "Test Restaurant Ltd",
                "owner_first_name": "Ama",
                "owner_last_name": "Mensah",
                "email": "ama@example.com",
                "phone_number": "+233200000000",
                "country_code": "GH",
                "plan": self.plan.pk,
                "billing_cycle": "MONTHLY",
            },
        )

        self.assertRedirects(
            response,
            "https://checkout.paystack.com/test-checkout",
            fetch_redirect_response=False,
        )

        self.assertFalse(
            get_user_model().objects.filter(
                email="ama@example.com"
            ).exists()
        )

        self.assertFalse(
            Organization.objects.filter(
                email="ama@example.com"
            ).exists()
        )

        intent = SubscriptionPurchaseIntent.objects.get(
            email="ama@example.com"
        )

        self.assertEqual(
            intent.status,
            SubscriptionPurchaseIntent.Status.PENDING,
        )

        initialize.assert_called_once()

    @patch(
        "apps.platform_admin.payment_services.send_mail",
        return_value=1,
    )
    @patch(
        "apps.platform_admin.views.verify_transaction",
        return_value={
            "status": "success",
            "reference": "SS-test-reference",
            "amount": 15000,
            "currency": "GHS",
            "channel": "mobile_money",
            "paid_at": "2026-12-15T12:00:00.000Z",
            "customer": {
                "email": "ama@example.com",
            },
        },
    )
    def test_verified_payment_provisions_owner_and_sends_one_combined_email(
        self,
        verify,
        send_email,
    ):
        intent = SubscriptionPurchaseIntent.objects.create(
            organization_name="Test Restaurant",
            business_name="Test Restaurant Ltd",
            owner_first_name="Ama",
            owner_last_name="Mensah",
            email="ama@example.com",
            phone_number="+233200000000",
            country_code="GH",
            plan=self.plan,
            billing_cycle="MONTHLY",
            amount=Decimal("150.00"),
            currency="GHS",
            gateway_reference="SS-test-reference",
        )

        response = self.client.get(
            reverse("platform_admin:paystack_callback"),
            {
                "reference": intent.gateway_reference,
            },
        )

        self.assertEqual(response.status_code, 302)

        organization = Organization.objects.get(
            email="ama@example.com"
        )

        owner = get_user_model().objects.get(
            email="ama@example.com"
        )

        membership = Membership.objects.get(
            organization=organization,
            user=owner,
            role=Membership.Role.OWNER,
        )

        payment = SubscriptionPayment.objects.get(
            gateway_reference=intent.gateway_reference
        )

        payment.subscription.refresh_from_db()
        payment.refresh_from_db()
        intent.refresh_from_db()
        organization.refresh_from_db()

        self.assertTrue(membership.is_active)

        self.assertEqual(
            organization.status,
            Organization.Status.ACTIVE,
        )

        self.assertEqual(
            payment.status,
            SubscriptionPayment.Status.VERIFIED,
        )

        self.assertEqual(
            payment.subscription.status,
            OrganizationSubscription.Status.ACTIVE,
        )

        self.assertEqual(
            intent.status,
            SubscriptionPurchaseIntent.Status.COMPLETED,
        )

        self.assertIsNotNone(
            payment.customer_email_sent_at
        )

        self.assertIsNotNone(
            organization.owner_setup_email_sent_at
        )

        # One email must contain both the receipt and setup link.
        send_email.assert_called_once()

        email_subject = send_email.call_args.args[0]
        email_body = send_email.call_args.args[1]
        email_recipients = send_email.call_args.args[3]

        self.assertIn(
            "SmartServe subscription is active",
            email_subject,
        )

        self.assertIn(
            "PAYMENT CONFIRMATION",
            email_body,
        )

        self.assertIn(
            "GET STARTED WITH SMARTSERVE",
            email_body,
        )

        self.assertIn(
            "SET UP MY ACCOUNT AND START ONBOARDING",
            email_body,
        )

        self.assertIn(
            "SS-test-reference",
            email_body,
        )

        self.assertIn(
            "http://testserver/",
            email_body,
        )

        self.assertEqual(
            email_recipients,
            ["ama@example.com"],
        )

        verify.assert_called_once_with(
            intent.gateway_reference
        )

    @patch(
        "apps.platform_admin.payment_services.send_mail",
        side_effect=[0, 1],
    )
    @patch(
        "apps.platform_admin.views.verify_transaction",
        return_value={
            "status": "success",
            "reference": "SS-retry-reference",
            "amount": 15000,
            "currency": "GHS",
            "channel": "mobile_money",
            "paid_at": "2026-12-15T12:00:00.000Z",
            "customer": {
                "email": "retry@example.com",
            },
        },
    )
    def test_verified_payment_can_retry_failed_email_without_extending_subscription(
        self,
        verify,
        send_email,
    ):
        intent = SubscriptionPurchaseIntent.objects.create(
            organization_name="Retry Restaurant",
            business_name="Retry Restaurant Ltd",
            owner_first_name="Akosua",
            owner_last_name="Mensah",
            email="retry@example.com",
            phone_number="+233200000001",
            country_code="GH",
            plan=self.plan,
            billing_cycle="MONTHLY",
            amount=Decimal("150.00"),
            currency="GHS",
            gateway_reference="SS-retry-reference",
        )

        callback_url = reverse(
            "platform_admin:paystack_callback"
        )

        first_response = self.client.get(
            callback_url,
            {
                "reference": intent.gateway_reference,
            },
        )

        self.assertEqual(first_response.status_code, 302)

        payment = SubscriptionPayment.objects.get(
            gateway_reference=intent.gateway_reference
        )

        payment.refresh_from_db()

        self.assertEqual(
            payment.status,
            SubscriptionPayment.Status.VERIFIED,
        )

        self.assertIsNone(
            payment.customer_email_sent_at
        )

        original_period_end = (
            payment.subscription.current_period_end
        )

        # A second callback must retry the email only.
        second_response = self.client.get(
            callback_url,
            {
                "reference": intent.gateway_reference,
            },
        )

        self.assertEqual(second_response.status_code, 302)

        payment.refresh_from_db()
        payment.subscription.refresh_from_db()

        self.assertEqual(
            payment.status,
            SubscriptionPayment.Status.VERIFIED,
        )

        self.assertIsNotNone(
            payment.customer_email_sent_at
        )

        self.assertEqual(
            payment.subscription.current_period_end,
            original_period_end,
        )

        self.assertEqual(
            send_email.call_count,
            2,
        )

        # Paystack verification is not repeated for an already
        # verified payment.
        verify.assert_called_once_with(
            intent.gateway_reference
        )


class OrganizationArchiveTests(TestCase):

    def setUp(self):
        self.owner = get_user_model().objects.create_superuser(
            email="platform-owner@example.com",
            password="StrongTestPassword!123",
        )

        self.organization = Organization.objects.create(
            name="Archive Test Restaurant",
            email="restaurant@example.com",
            country_code="GH",
        )

        self.client.force_login(self.owner)

    def test_archive_hides_organization_and_preserves_record(self):
        response = self.client.post(
            reverse(
                "platform_admin:organization_archive_change",
                args=[
                    self.organization.pk,
                    "archive",
                ],
            ),
            {
                "reason": "Customer requested account closure.",
            },
        )

        self.assertRedirects(
            response,
            reverse("platform_admin:organizations"),
        )

        self.organization.refresh_from_db()

        self.assertTrue(
            self.organization.is_archived
        )

        self.assertIsNotNone(
            self.organization.archived_at
        )

        self.assertTrue(
            Organization.objects.filter(
                pk=self.organization.pk
            ).exists()
        )

        history = self.organization.status_history.get(
            action="ARCHIVED"
        )

        self.assertEqual(
            history.performed_by,
            self.owner,
        )

        self.assertEqual(
            history.reason,
            "Customer requested account closure.",
        )

    def test_archived_organization_is_not_in_default_list(self):
        self.organization.is_archived = True

        self.organization.save(
            update_fields=[
                "is_archived",
                "updated_at",
            ]
        )

        response = self.client.get(
            reverse("platform_admin:organizations")
        )

        self.assertNotContains(
            response,
            "Archive Test Restaurant",
        )

        archived_response = self.client.get(
            reverse("platform_admin:organizations"),
            {
                "show_archived": "1",
            },
        )

        self.assertContains(
            archived_response,
            "Archive Test Restaurant",
        )

    def test_restore_does_not_change_operational_status(self):
        self.organization.status = Organization.Status.SUSPENDED
        self.organization.is_archived = True

        self.organization.save(
            update_fields=[
                "status",
                "is_archived",
                "updated_at",
            ]
        )

        response = self.client.post(
            reverse(
                "platform_admin:organization_archive_change",
                args=[
                    self.organization.pk,
                    "restore",
                ],
            ),
            {
                "reason": "Organization closure review completed.",
            },
        )

        self.assertRedirects(
            response,
            reverse("platform_admin:organizations"),
        )

        self.organization.refresh_from_db()

        self.assertFalse(
            self.organization.is_archived
        )

        self.assertIsNone(
            self.organization.archived_at
        )

        self.assertEqual(
            self.organization.status,
            Organization.Status.SUSPENDED,
        )

        self.assertTrue(
            self.organization.status_history.filter(
                action="RESTORED"
            ).exists()
        )

    def test_archived_organization_is_blocked_from_public_ordering(self):
        from apps.platform_admin.access import (
            get_organization_access_issue,
        )

        self.organization.is_archived = True

        self.organization.save(
            update_fields=[
                "is_archived",
                "updated_at",
            ]
        )

        issue = get_organization_access_issue(
            self.organization
        )

        self.assertIsNotNone(issue)

        self.assertEqual(
            issue["code"],
            "organization_archived",
        )

    def test_archive_preserves_memberships_subscriptions_and_payments(self):
        from django.utils import timezone

        membership = Membership.objects.create(
            user=self.owner,
            organization=self.organization,
            role=Membership.Role.OWNER,
            branch=None,
            is_active=True,
        )

        plan = SubscriptionPlan.objects.create(
            name="Archive Preservation Plan",
            code="archive-preservation-plan",
        )

        subscription = OrganizationSubscription.objects.create(
            organization=self.organization,
            plan=plan,
            status=OrganizationSubscription.Status.ACTIVE,
            billing_cycle=OrganizationSubscription.BillingCycle.MONTHLY,
            currency="GHS",
            starts_at=timezone.now(),
            current_period_start=timezone.now(),
            current_period_end=timezone.now(),
            is_current=True,
        )

        payment = SubscriptionPayment.objects.create(
            subscription=subscription,
            amount=Decimal("150.00"),
            currency="GHS",
            payment_method=SubscriptionPayment.PaymentMethod.CASH,
            status=SubscriptionPayment.Status.VERIFIED,
            recorded_by=self.owner,
            verified_by=self.owner,
            verified_at=timezone.now(),
            paid_at=timezone.now(),
        )

        self.client.post(
            reverse(
                "platform_admin:organization_archive_change",
                args=[
                    self.organization.pk,
                    "archive",
                ],
            ),
            {
                "reason": "Preserve all records during account closure.",
            },
        )

        self.assertTrue(
            Membership.objects.filter(
                pk=membership.pk
            ).exists()
        )

        self.assertTrue(
            OrganizationSubscription.objects.filter(
                pk=subscription.pk
            ).exists()
        )

        self.assertTrue(
            SubscriptionPayment.objects.filter(
                pk=payment.pk
            ).exists()
        )


class SubscriptionEditTests(TestCase):

    def setUp(self):
        from django.utils import timezone

        self.owner = get_user_model().objects.create_superuser(
            email="subscription-owner@example.com",
            password="StrongTestPassword!123",
        )

        self.organization = Organization.objects.create(
            name="Subscription Edit Restaurant",
            email="subscription-restaurant@example.com",
            country_code="GH",
        )

        self.plan = SubscriptionPlan.objects.create(
            name="Starter Edit Plan",
            code="starter-edit-plan",
            is_active=True,
        )

        self.new_plan = SubscriptionPlan.objects.create(
            name="Professional Edit Plan",
            code="professional-edit-plan",
            is_active=True,
        )

        self.period_end = timezone.now()

        self.subscription = OrganizationSubscription.objects.create(
            organization=self.organization,
            plan=self.plan,
            status=OrganizationSubscription.Status.ACTIVE,
            billing_cycle=OrganizationSubscription.BillingCycle.MONTHLY,
            currency="GHS",
            starts_at=timezone.now(),
            current_period_start=timezone.now(),
            current_period_end=self.period_end,
            is_current=True,
            created_by=self.owner,
        )

        self.client.force_login(self.owner)

    def test_platform_owner_can_edit_plan_and_billing_cycle_with_audit(self):
        response = self.client.post(
            reverse(
                "platform_admin:subscription_edit",
                args=[self.subscription.pk],
            ),
            {
                "plan": self.new_plan.pk,
                "billing_cycle": (
                    OrganizationSubscription.BillingCycle.ANNUAL
                ),
                "notes": "Customer selected annual billing.",
                "reason": "Customer renewed on the annual plan.",
            },
        )

        self.assertRedirects(
            response,
            reverse("platform_admin:subscriptions"),
        )

        self.subscription.refresh_from_db()

        self.assertEqual(
            self.subscription.plan,
            self.new_plan,
        )

        self.assertEqual(
            self.subscription.billing_cycle,
            OrganizationSubscription.BillingCycle.ANNUAL,
        )

        self.assertEqual(
            self.subscription.status,
            OrganizationSubscription.Status.ACTIVE,
        )

        self.assertEqual(
            self.subscription.current_period_end,
            self.period_end,
        )

        self.assertFalse(
            self.subscription.payments.exists()
        )

        history = SubscriptionChangeHistory.objects.get(
            subscription=self.subscription
        )

        self.assertEqual(
            history.changed_by,
            self.owner,
        )

        self.assertEqual(
            history.reason,
            "Customer renewed on the annual plan.",
        )

        self.assertEqual(
            history.before_data["plan"],
            "Starter Edit Plan",
        )

        self.assertEqual(
            history.after_data["plan"],
            "Professional Edit Plan",
        )

    def test_subscription_list_displays_edit_action(self):
        response = self.client.get(
            reverse("platform_admin:subscriptions")
        )

        self.assertContains(
            response,
            reverse(
                "platform_admin:subscription_edit",
                args=[self.subscription.pk],
            ),
        )

    def test_edit_does_not_allow_archived_organization(self):
        self.organization.is_archived = True

        self.organization.save(
            update_fields=[
                "is_archived",
                "updated_at",
            ]
        )

        response = self.client.get(
            reverse(
                "platform_admin:subscription_edit",
                args=[self.subscription.pk],
            )
        )

        self.assertEqual(
            response.status_code,
            404,
        )
