
from django.contrib.auth import get_user_model
from django.core.exceptions import PermissionDenied
from django.test import TestCase, override_settings
from django.urls import reverse

from .models import (
    Branch,
    Membership,
    Organization,
    QRAccessPolicy,
)
from .views import (
    _branch_manager_qr_download_enabled,
    _require_qr_download_access,
)


User = get_user_model()


@override_settings(
    SMARTSERVE_PUBLIC_BASE_URL="https://smartserve.example.com"
)
class BranchQRAccessTests(TestCase):
    """Test branch-specific QR download permissions."""

    @classmethod
    def setUpTestData(cls):
        cls.organization = Organization.objects.create(
            name="Naams Kitchen Annex",
            business_name="Naams Kitchen Annex",
        )

        cls.other_organization = Organization.objects.create(
            name="Other Restaurant",
            business_name="Other Restaurant",
        )

        cls.branch_a = Branch.objects.create(
            organization=cls.organization,
            name="Accra Central",
            branch_code="ACC-001",
            is_active=True,
        )

        cls.branch_b = Branch.objects.create(
            organization=cls.organization,
            name="East Legon",
            branch_code="ACC-002",
            is_active=True,
        )

        cls.branch_c = Branch.objects.create(
            organization=cls.organization,
            name="Tema",
            branch_code="ACC-003",
            is_active=True,
        )

        cls.other_branch = Branch.objects.create(
            organization=cls.other_organization,
            name="Other Branch",
            branch_code="OTH-001",
            is_active=True,
        )

        cls.owner = User.objects.create_user(
            email="owner@smartserve.test",
            password="TestPassword123!",
        )

        cls.admin = User.objects.create_user(
            email="admin@smartserve.test",
            password="TestPassword123!",
        )

        cls.manager = User.objects.create_user(
            email="manager@smartserve.test",
            password="TestPassword123!",
        )

        cls.cashier = User.objects.create_user(
            email="cashier@smartserve.test",
            password="TestPassword123!",
        )

        cls.other_manager = User.objects.create_user(
            email="othermanager@smartserve.test",
            password="TestPassword123!",
        )

        cls.super_admin = User.objects.create_superuser(
            email="superadmin@smartserve.test",
            password="TestPassword123!",
        )

        Membership.objects.create(
            user=cls.owner,
            organization=cls.organization,
            branch=None,
            role=Membership.Role.OWNER,
            is_active=True,
        )

        Membership.objects.create(
            user=cls.admin,
            organization=cls.organization,
            branch=None,
            role=Membership.Role.ADMIN,
            is_active=True,
        )

        # This manager has two active branch assignments.
        Membership.objects.create(
            user=cls.manager,
            organization=cls.organization,
            branch=cls.branch_a,
            role=Membership.Role.BRANCH_MANAGER,
            is_active=True,
        )

        Membership.objects.create(
            user=cls.manager,
            organization=cls.organization,
            branch=cls.branch_b,
            role=Membership.Role.BRANCH_MANAGER,
            is_active=True,
        )

        Membership.objects.create(
            user=cls.cashier,
            organization=cls.organization,
            branch=cls.branch_a,
            role=Membership.Role.CASHIER,
            is_active=True,
        )

        Membership.objects.create(
            user=cls.other_manager,
            organization=cls.other_organization,
            branch=cls.other_branch,
            role=Membership.Role.BRANCH_MANAGER,
            is_active=True,
        )

    def setUp(self):
        QRAccessPolicy.objects.update_or_create(
            pk=1,
            defaults={
                "branch_managers_can_download": True,
            },
        )

    def qr_download_url(self, branch, organization=None):
        organization = organization or self.organization

        return reverse(
            "restaurants:branch_qr_download",
            kwargs={
                "organization_id": organization.pk,
                "branch_id": branch.pk,
            },
        )

    def create_policy(self, enabled):
        policy, _ = QRAccessPolicy.objects.update_or_create(
            pk=1,
            defaults={
                "branch_managers_can_download": enabled,
            },
        )

        return policy

    def assert_qr_download_succeeds(self, user, branch):
        self.client.force_login(user)

        response = self.client.get(
            self.qr_download_url(branch)
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            response["Content-Type"],
            "image/png",
        )
        self.assertIn(
            "attachment;",
            response["Content-Disposition"],
        )
        self.assertGreater(len(response.content), 100)

    def assert_qr_download_denied(self, user, branch):
        self.client.force_login(user)

        response = self.client.get(
            self.qr_download_url(branch)
        )

        self.assertEqual(response.status_code, 403)

    # ---------------------------------------------------------
    # OWNER AND ADMIN ACCESS
    # ---------------------------------------------------------

    def test_owner_can_download_every_branch_qr(self):
        for branch in [
            self.branch_a,
            self.branch_b,
            self.branch_c,
        ]:
            with self.subTest(branch=branch.name):
                self.assert_qr_download_succeeds(
                    self.owner,
                    branch,
                )

    def test_admin_can_download_every_branch_qr(self):
        for branch in [
            self.branch_a,
            self.branch_b,
            self.branch_c,
        ]:
            with self.subTest(branch=branch.name):
                self.assert_qr_download_succeeds(
                    self.admin,
                    branch,
                )

    def test_owner_access_is_not_blocked_by_global_policy(self):
        self.create_policy(False)

        self.assert_qr_download_succeeds(
            self.owner,
            self.branch_c,
        )

    def test_admin_access_is_not_blocked_by_organization_override(self):
        self.organization.branch_manager_qr_download_override = False
        self.organization.save(
            update_fields=[
                "branch_manager_qr_download_override",
            ]
        )

        self.assert_qr_download_succeeds(
            self.admin,
            self.branch_c,
        )

    # ---------------------------------------------------------
    # BRANCH MANAGER ACCESS
    # ---------------------------------------------------------

    def test_manager_can_download_first_assigned_branch(self):
        self.assert_qr_download_succeeds(
            self.manager,
            self.branch_a,
        )

    def test_manager_can_download_second_assigned_branch(self):
        self.assert_qr_download_succeeds(
            self.manager,
            self.branch_b,
        )

    def test_manager_cannot_download_unassigned_branch(self):
        self.assert_qr_download_denied(
            self.manager,
            self.branch_c,
        )

    def test_manager_cannot_download_another_organizations_branch(self):
        self.client.force_login(self.manager)

        response = self.client.get(
            self.qr_download_url(
                self.other_branch,
                self.other_organization,
            )
        )

        self.assertEqual(response.status_code, 403)

    # ---------------------------------------------------------
    # GLOBAL POLICY
    # ---------------------------------------------------------

    def test_global_policy_enabled_allows_assigned_manager(self):
        self.create_policy(True)

        self.assertTrue(
            _branch_manager_qr_download_enabled(
                self.organization
            )
        )

        self.assert_qr_download_succeeds(
            self.manager,
            self.branch_a,
        )

    def test_global_policy_disabled_denies_branch_manager(self):
        self.create_policy(False)

        self.assertFalse(
            _branch_manager_qr_download_enabled(
                self.organization
            )
        )

        self.assert_qr_download_denied(
            self.manager,
            self.branch_a,
        )

    # ---------------------------------------------------------
    # ORGANIZATION OVERRIDES
    # ---------------------------------------------------------

    def test_organization_true_override_overrides_global_false(self):
        self.create_policy(False)

        self.organization.branch_manager_qr_download_override = True
        self.organization.save(
            update_fields=[
                "branch_manager_qr_download_override",
            ]
        )

        self.assertTrue(
            _branch_manager_qr_download_enabled(
                self.organization
            )
        )

        self.assert_qr_download_succeeds(
            self.manager,
            self.branch_a,
        )

    def test_organization_false_override_overrides_global_true(self):
        self.create_policy(True)

        self.organization.branch_manager_qr_download_override = False
        self.organization.save(
            update_fields=[
                "branch_manager_qr_download_override",
            ]
        )

        self.assertFalse(
            _branch_manager_qr_download_enabled(
                self.organization
            )
        )

        self.assert_qr_download_denied(
            self.manager,
            self.branch_a,
        )

    def test_none_override_inherits_global_policy(self):
        self.create_policy(False)

        self.organization.branch_manager_qr_download_override = None
        self.organization.save(
            update_fields=[
                "branch_manager_qr_download_override",
            ]
        )

        self.assertFalse(
            _branch_manager_qr_download_enabled(
                self.organization
            )
        )

    # ---------------------------------------------------------
    # OTHER STAFF AND SECURITY
    # ---------------------------------------------------------

    def test_cashier_cannot_download_qr_when_policy_enabled(self):
        self.create_policy(True)

        self.assert_qr_download_denied(
            self.cashier,
            self.branch_a,
        )

    def test_inactive_branch_cannot_be_downloaded(self):
        self.branch_a.is_active = False
        self.branch_a.save(
            update_fields=["is_active"]
        )

        self.client.force_login(self.manager)

        response = self.client.get(
            self.qr_download_url(self.branch_a)
        )

        self.assertEqual(response.status_code, 302)

    def test_manager_cannot_download_without_active_membership(self):
        membership = Membership.objects.get(
            user=self.manager,
            branch=self.branch_a,
        )

        membership.is_active = False
        membership.save(
            update_fields=["is_active"]
        )

        self.assert_qr_download_denied(
            self.manager,
            self.branch_a,
        )

    def test_other_organization_manager_cannot_access_current_organization(self):
        self.client.force_login(self.other_manager)

        response = self.client.get(
            self.qr_download_url(self.branch_a)
        )

        self.assertEqual(response.status_code, 403)

    def test_anonymous_user_must_log_in(self):
        response = self.client.get(
            self.qr_download_url(self.branch_a)
        )

        self.assertEqual(response.status_code, 302)

    # ---------------------------------------------------------
    # DIRECT PERMISSION CHECKS
    # ---------------------------------------------------------

    def test_direct_permission_check_allows_owner(self):
        _require_qr_download_access(
            self.owner,
            self.organization,
            self.branch_c,
        )

    def test_direct_permission_check_allows_assigned_manager(self):
        _require_qr_download_access(
            self.manager,
            self.organization,
            self.branch_a,
        )

    def test_direct_permission_check_rejects_unassigned_manager(self):
        with self.assertRaises(PermissionDenied):
            _require_qr_download_access(
                self.manager,
                self.organization,
                self.branch_c,
            )

    def test_direct_permission_check_rejects_cashier(self):
        with self.assertRaises(PermissionDenied):
            _require_qr_download_access(
                self.cashier,
                self.organization,
                self.branch_a,
            )
