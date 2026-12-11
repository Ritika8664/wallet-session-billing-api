from decimal import Decimal

from django.urls import reverse
from rest_framework import status
from rest_framework.test import APITestCase

from accounts.models import User
from wallet.models import RechargeTransaction


class WalletAndRechargeTests(APITestCase):
    """Tests for wallet balance viewing, recharge initiation, and idempotent callbacks."""

    def setUp(self):
        self.user = User.objects.create_user(
            username="alice",
            email="alice@example.com",
            password="password123",
            role=User.Role.USER,
        )

    def test_view_wallet_balance(self):
        self.client.force_authenticate(user=self.user)
        resp = self.client.get(reverse("wallet-detail"))
        self.assertEqual(resp.status_code, status.HTTP_200_OK)
        self.assertEqual(Decimal(resp.data["balance"]), Decimal("0.00"))

    def test_duplicate_success_callback_credits_wallet_only_once(self):
        self.client.force_authenticate(user=self.user)

        init_resp = self.client.post(
            reverse("wallet-recharge"),
            {"amount": "150.00"},
            format="json",
        )
        self.assertEqual(init_resp.status_code, status.HTTP_201_CREATED)
        self.assertEqual(init_resp.data["status"], RechargeTransaction.Status.PENDING)
        reference = init_resp.data["reference"]

        # Wallet is still 0 before callback succeeds
        self.user.wallet.refresh_from_db()
        self.assertEqual(self.user.wallet.balance, Decimal("0.00"))

        # First successful callback credits wallet
        cb1 = self.client.post(
            reverse("wallet-recharge-callback"),
            {"reference": reference, "status": "success"},
            format="json",
        )
        self.assertEqual(cb1.status_code, status.HTTP_200_OK)
        self.assertFalse(cb1.data["already_processed"])
        self.assertEqual(Decimal(cb1.data["wallet_balance"]), Decimal("150.00"))

        # Duplicate successful callback does NOT credit twice
        cb2 = self.client.post(
            reverse("wallet-recharge-callback"),
            {"reference": reference, "status": "success"},
            format="json",
        )
        self.assertEqual(cb2.status_code, status.HTTP_200_OK)
        self.assertTrue(cb2.data["already_processed"])
        self.assertEqual(Decimal(cb2.data["wallet_balance"]), Decimal("150.00"))

        self.user.wallet.refresh_from_db()
        self.assertEqual(self.user.wallet.balance, Decimal("150.00"))

    def test_failed_callback_does_not_credit_and_blocks_later_success(self):
        self.client.force_authenticate(user=self.user)
        init_resp = self.client.post(
            reverse("wallet-recharge"),
            {"amount": "100.00"},
            format="json",
        )
        reference = init_resp.data["reference"]

        cb_fail = self.client.post(
            reverse("wallet-recharge-callback"),
            {"reference": reference, "status": "failed"},
            format="json",
        )
        self.assertEqual(cb_fail.status_code, status.HTTP_200_OK)
        self.assertFalse(cb_fail.data["already_processed"])
        self.assertEqual(cb_fail.data["transaction"]["status"], RechargeTransaction.Status.FAILED)
        self.assertEqual(Decimal(cb_fail.data["wallet_balance"]), Decimal("0.00"))

        # Subsequent success callback on an already failed transaction must not credit
        cb_retry = self.client.post(
            reverse("wallet-recharge-callback"),
            {"reference": reference, "status": "success"},
            format="json",
        )
        self.assertEqual(cb_retry.status_code, status.HTTP_200_OK)
        self.assertTrue(cb_retry.data["already_processed"])
        self.assertEqual(cb_retry.data["transaction"]["status"], RechargeTransaction.Status.FAILED)
        self.assertEqual(Decimal(cb_retry.data["wallet_balance"]), Decimal("0.00"))

    def test_unknown_reference_returns_404_and_invalid_amount_returns_400(self):
        self.client.force_authenticate(user=self.user)
        bad_amount = self.client.post(
            reverse("wallet-recharge"),
            {"amount": "-50.00"},
            format="json",
        )
        self.assertEqual(bad_amount.status_code, status.HTTP_400_BAD_REQUEST)

        unknown_cb = self.client.post(
            reverse("wallet-recharge-callback"),
            {"reference": "RCH-DOESNOTEXIST", "status": "success"},
            format="json",
        )
        self.assertEqual(unknown_cb.status_code, status.HTTP_404_NOT_FOUND)
