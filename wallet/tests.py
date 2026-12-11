from decimal import Decimal

from django.db import IntegrityError
from django.urls import reverse
from rest_framework import status
from rest_framework.test import APITestCase

from accounts.models import User
from wallet.models import RechargeTransaction, Wallet


class WalletAndRechargeTests(APITestCase):
    """Tests for wallet balance viewing, recharge initiation, and idempotent callbacks."""

    def setUp(self):
        self.user = User.objects.create_user(
            username="alice",
            email="alice@example.com",
            password="password123",
            role=User.Role.USER,
        )
        self.other_user = User.objects.create_user(
            username="charlie",
            email="charlie@example.com",
            password="password123",
            role=User.Role.USER,
        )

    def test_view_wallet_balance_and_isolation(self):
        Wallet.objects.filter(user=self.other_user).update(balance=Decimal("500.00"))

        self.client.force_authenticate(user=self.user)
        resp = self.client.get(reverse("wallet-detail"))
        self.assertEqual(resp.status_code, status.HTTP_200_OK)
        self.assertEqual(resp.data["user_id"], self.user.id)
        self.assertEqual(Decimal(resp.data["balance"]), Decimal("0.00"))

        # Create a recharge for other_user and ensure Alice's recharge list does not see it
        RechargeTransaction.objects.create(
            user=self.other_user,
            amount=Decimal("250.00"),
            reference="RCH-OTHER-01",
            status=RechargeTransaction.Status.SUCCESS,
        )
        list_resp = self.client.get(reverse("wallet-recharge-list"))
        self.assertEqual(list_resp.status_code, status.HTTP_200_OK)
        self.assertEqual(len(list_resp.data), 0)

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

        # Failed callback received AFTER a successful callback does not revert or alter balance
        cb_late_fail = self.client.post(
            reverse("wallet-recharge-callback"),
            {"reference": reference, "status": "failed"},
            format="json",
        )
        self.assertEqual(cb_late_fail.status_code, status.HTTP_200_OK)
        self.assertTrue(cb_late_fail.data["already_processed"])
        self.assertEqual(
            cb_late_fail.data["transaction"]["status"],
            RechargeTransaction.Status.SUCCESS,
        )
        self.assertEqual(Decimal(cb_late_fail.data["wallet_balance"]), Decimal("150.00"))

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

    def test_invalid_amounts_duplicate_reference_and_unknown_reference(self):
        self.client.force_authenticate(user=self.user)
        for bad_payload in (
            {"amount": "0.00"},
            {"amount": "-50.00"},
            {"amount": "10.123"},
        ):
            bad_resp = self.client.post(
                reverse("wallet-recharge"),
                bad_payload,
                format="json",
            )
            self.assertEqual(bad_resp.status_code, status.HTTP_400_BAD_REQUEST)

        # Duplicate custom reference is rejected
        first = self.client.post(
            reverse("wallet-recharge"),
            {"amount": "50.00", "reference": "RCH-UNIQUE-1"},
            format="json",
        )
        self.assertEqual(first.status_code, status.HTTP_201_CREATED)
        dup_ref = self.client.post(
            reverse("wallet-recharge"),
            {"amount": "50.00", "reference": "RCH-UNIQUE-1"},
            format="json",
        )
        self.assertEqual(dup_ref.status_code, status.HTTP_400_BAD_REQUEST)

        unknown_cb = self.client.post(
            reverse("wallet-recharge-callback"),
            {"reference": "RCH-DOESNOTEXIST", "status": "success"},
            format="json",
        )
        self.assertEqual(unknown_cb.status_code, status.HTTP_404_NOT_FOUND)

    def test_database_constraint_prevents_negative_wallet_balance(self):
        with self.assertRaises(IntegrityError):
            Wallet.objects.filter(user=self.user).update(balance=Decimal("-1.00"))
