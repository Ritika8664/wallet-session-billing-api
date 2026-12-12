from datetime import timedelta
from decimal import Decimal
from unittest.mock import patch

from django.db import IntegrityError
from django.urls import reverse
from django.utils import timezone
from rest_framework import status
from rest_framework.test import APITestCase

from accounts.models import User
from consultations.models import ConsultationSession


class ConsultationLifecycleAndBillingTests(APITestCase):
    """Tests covering all mandatory scenarios, transitions, billing, and authorization."""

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
        self.provider = User.objects.create_user(
            username="dr_bob",
            email="bob@example.com",
            password="password123",
            role=User.Role.PROVIDER,
        )
        self.other_provider = User.objects.create_user(
            username="dr_eve",
            email="eve@example.com",
            password="password123",
            role=User.Role.PROVIDER,
        )

    def _recharge_user(self, user: User, amount: str) -> None:
        self.client.force_authenticate(user=user)
        init_resp = self.client.post(
            reverse("wallet-recharge"),
            {"amount": amount},
            format="json",
        )
        self.assertEqual(init_resp.status_code, status.HTTP_201_CREATED)
        reference = init_resp.data["reference"]

        cb_resp = self.client.post(
            reverse("wallet-recharge-callback"),
            {"reference": reference, "status": "success"},
            format="json",
        )
        self.assertEqual(cb_resp.status_code, status.HTTP_200_OK)

    def _prepare_accepted_session(self, per_minute_cost: str = "10.00") -> int:
        self.client.force_authenticate(user=self.user)
        create_resp = self.client.post(
            reverse("session-list-create"),
            {"per_minute_cost": per_minute_cost},
            format="json",
        )
        self.assertEqual(create_resp.status_code, status.HTTP_201_CREATED)
        session_id = create_resp.data["id"]

        assign_resp = self.client.post(
            reverse("session-assign-provider", kwargs={"session_id": session_id}),
            {"provider_id": self.provider.id},
            format="json",
        )
        self.assertEqual(assign_resp.status_code, status.HTTP_200_OK)

        self.client.force_authenticate(user=self.provider)
        accept_resp = self.client.post(
            reverse("session-accept", kwargs={"session_id": session_id}),
            format="json",
        )
        self.assertEqual(accept_resp.status_code, status.HTTP_200_OK)
        return session_id

    def test_1_insufficient_balance_cannot_start_session(self):
        """Scenario 1: User with less than 5x per-minute cost cannot start a session."""
        # Required = 5 * 10.00 = 50.00; recharge only 40.00
        self._recharge_user(self.user, "40.00")
        session_id = self._prepare_accepted_session(per_minute_cost="10.00")

        self.client.force_authenticate(user=self.user)
        start_resp = self.client.post(
            reverse("session-start", kwargs={"session_id": session_id}),
            format="json",
        )
        self.assertEqual(start_resp.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertIn("Minimum required", start_resp.data["detail"])

        session = ConsultationSession.objects.get(pk=session_id)
        self.assertEqual(session.status, ConsultationSession.Status.ACCEPTED_BY_PROVIDER)
        self.assertIsNone(session.start_time)

    def test_2_happy_path_recharge_to_end_and_wallet_deduction(self):
        """Scenario 2: Recharge -> Create -> Assign -> Accept -> Start -> Bill 2 mins -> End."""
        self._recharge_user(self.user, "100.00")
        session_id = self._prepare_accepted_session(per_minute_cost="10.00")

        self.client.force_authenticate(user=self.user)
        start_resp = self.client.post(
            reverse("session-start", kwargs={"session_id": session_id}),
            format="json",
        )
        self.assertEqual(start_resp.status_code, status.HTTP_200_OK)
        self.assertEqual(start_resp.data["status"], ConsultationSession.Status.IN_PROGRESS)

        # Simulate 2 minutes and 10 seconds elapsed
        session = ConsultationSession.objects.get(pk=session_id)
        session.start_time = timezone.now() - timedelta(minutes=2, seconds=10)
        session.save(update_fields=["start_time"])

        bill_resp = self.client.post(
            reverse("session-bill", kwargs={"session_id": session_id}),
            format="json",
        )
        self.assertEqual(bill_resp.status_code, status.HTTP_200_OK)
        self.assertEqual(bill_resp.data["newly_billed_minutes"], 2)
        self.assertEqual(Decimal(bill_resp.data["amount_charged_now"]), Decimal("20.00"))
        self.assertFalse(bill_resp.data["auto_ended"])
        self.assertEqual(Decimal(bill_resp.data["wallet_balance"]), Decimal("80.00"))

        end_resp = self.client.post(
            reverse("session-user-end", kwargs={"session_id": session_id}),
            {"reason": "consultation_finished"},
            format="json",
        )
        self.assertEqual(end_resp.status_code, status.HTTP_200_OK)
        self.assertEqual(end_resp.data["status"], ConsultationSession.Status.COMPLETED)
        self.assertEqual(end_resp.data["ended_by"], ConsultationSession.EndedBy.USER)
        self.assertEqual(end_resp.data["ending_reason"], "consultation_finished")
        self.assertEqual(end_resp.data["billed_minutes"], 2)
        self.assertEqual(Decimal(end_resp.data["total_amount_charged"]), Decimal("20.00"))

        self.user.wallet.refresh_from_db()
        self.assertEqual(self.user.wallet.balance, Decimal("80.00"))

    def test_3_insufficient_balance_during_session_auto_ends_non_negative(self):
        """Scenario 3: Wallet runs out mid-session; system auto-ends with non-negative wallet."""
        # Recharge 55.00 for a 10.00/min session (covers 5 minutes, leaves 5.00 remainder)
        self._recharge_user(self.user, "55.00")
        session_id = self._prepare_accepted_session(per_minute_cost="10.00")

        self.client.force_authenticate(user=self.user)
        start_resp = self.client.post(
            reverse("session-start", kwargs={"session_id": session_id}),
            format="json",
        )
        self.assertEqual(start_resp.status_code, status.HTTP_200_OK)

        # Simulate 6 full minutes elapsed; 6th minute cannot be covered
        session = ConsultationSession.objects.get(pk=session_id)
        session.start_time = timezone.now() - timedelta(minutes=6, seconds=5)
        session.save(update_fields=["start_time"])

        bill_resp = self.client.post(
            reverse("session-bill", kwargs={"session_id": session_id}),
            format="json",
        )
        self.assertEqual(bill_resp.status_code, status.HTTP_200_OK)
        self.assertTrue(bill_resp.data["auto_ended"])
        self.assertEqual(bill_resp.data["newly_billed_minutes"], 5)
        self.assertEqual(Decimal(bill_resp.data["amount_charged_now"]), Decimal("50.00"))
        self.assertEqual(Decimal(bill_resp.data["wallet_balance"]), Decimal("5.00"))

        session.refresh_from_db()
        self.assertEqual(session.status, ConsultationSession.Status.COMPLETED)
        self.assertEqual(session.ended_by, ConsultationSession.EndedBy.SYSTEM)
        self.assertEqual(session.ending_reason, "insufficient_balance")
        self.assertEqual(session.billed_minutes, 5)
        self.assertEqual(session.total_amount_charged, Decimal("50.00"))
        self.assertIsNotNone(session.end_time)

        self.user.wallet.refresh_from_db()
        self.assertGreaterEqual(self.user.wallet.balance, Decimal("0.00"))
        self.assertEqual(self.user.wallet.balance, Decimal("5.00"))

    def test_4_invalid_state_transitions_return_400(self):
        """Scenario 4: Ending before starting and skipping lifecycle states return HTTP 400."""
        self._recharge_user(self.user, "100.00")
        self.client.force_authenticate(user=self.user)

        create_resp = self.client.post(
            reverse("session-list-create"),
            {"per_minute_cost": "10.00"},
            format="json",
        )
        session_id = create_resp.data["id"]

        # End in unassigned status -> 400
        end_unassigned = self.client.post(
            reverse("session-user-end", kwargs={"session_id": session_id}),
            format="json",
        )
        self.assertEqual(end_unassigned.status_code, status.HTTP_400_BAD_REQUEST)

        # Start before assigning/accepting -> 400
        start_unassigned = self.client.post(
            reverse("session-start", kwargs={"session_id": session_id}),
            format="json",
        )
        self.assertEqual(start_unassigned.status_code, status.HTTP_400_BAD_REQUEST)

        # Bill before starting -> 400
        bill_unassigned = self.client.post(
            reverse("session-bill", kwargs={"session_id": session_id}),
            format="json",
        )
        self.assertEqual(bill_unassigned.status_code, status.HTTP_400_BAD_REQUEST)

        # Assign provider then try starting before provider accepts -> 400
        self.client.post(
            reverse("session-assign-provider", kwargs={"session_id": session_id}),
            {"provider_id": self.provider.id},
            format="json",
        )
        start_before_accept = self.client.post(
            reverse("session-start", kwargs={"session_id": session_id}),
            format="json",
        )
        self.assertEqual(start_before_accept.status_code, status.HTTP_400_BAD_REQUEST)

        # Provider ends before session starts -> 400
        self.client.force_authenticate(user=self.provider)
        provider_end_before_start = self.client.post(
            reverse("session-provider-end", kwargs={"session_id": session_id}),
            format="json",
        )
        self.assertEqual(provider_end_before_start.status_code, status.HTTP_400_BAD_REQUEST)

    def test_6_duplicate_billing_for_same_minute_charges_only_once(self):
        """Scenario 6: Triggering billing multiple times for the same elapsed minute charges once."""
        self._recharge_user(self.user, "100.00")
        session_id = self._prepare_accepted_session(per_minute_cost="10.00")

        self.client.force_authenticate(user=self.user)
        self.client.post(
            reverse("session-start", kwargs={"session_id": session_id}),
            format="json",
        )

        # Simulate 1 minute and 20 seconds elapsed
        session = ConsultationSession.objects.get(pk=session_id)
        session.start_time = timezone.now() - timedelta(minutes=1, seconds=20)
        session.save(update_fields=["start_time"])

        # First billing call charges minute 1
        bill_1 = self.client.post(
            reverse("session-bill", kwargs={"session_id": session_id}),
            format="json",
        )
        self.assertEqual(bill_1.status_code, status.HTTP_200_OK)
        self.assertEqual(bill_1.data["newly_billed_minutes"], 1)
        self.assertEqual(Decimal(bill_1.data["wallet_balance"]), Decimal("90.00"))

        # Second and third billing calls for the same minute charge nothing
        for _ in range(2):
            bill_dup = self.client.post(
                reverse("session-bill", kwargs={"session_id": session_id}),
                format="json",
            )
            self.assertEqual(bill_dup.status_code, status.HTTP_200_OK)
            self.assertEqual(bill_dup.data["newly_billed_minutes"], 0)
            self.assertEqual(Decimal(bill_dup.data["amount_charged_now"]), Decimal("0.00"))
            self.assertEqual(Decimal(bill_dup.data["wallet_balance"]), Decimal("90.00"))

        session.refresh_from_db()
        self.assertEqual(session.billed_minutes, 1)
        self.assertEqual(session.total_amount_charged, Decimal("10.00"))

    def test_provider_can_end_session_and_multiple_active_sessions_blocked(self):
        self._recharge_user(self.user, "100.00")
        session_id = self._prepare_accepted_session(per_minute_cost="10.00")

        # User cannot create a second active session while one is open
        self.client.force_authenticate(user=self.user)
        second_session = self.client.post(
            reverse("session-list-create"),
            {"per_minute_cost": "10.00"},
            format="json",
        )
        self.assertEqual(second_session.status_code, status.HTTP_400_BAD_REQUEST)

        # Start and then let provider end the session
        self.client.post(
            reverse("session-start", kwargs={"session_id": session_id}),
            format="json",
        )
        self.client.force_authenticate(user=self.provider)
        end_resp = self.client.post(
            reverse("session-provider-end", kwargs={"session_id": session_id}),
            format="json",
        )
        self.assertEqual(end_resp.status_code, status.HTTP_200_OK)
        self.assertEqual(end_resp.data["ended_by"], ConsultationSession.EndedBy.PROVIDER)
        self.assertEqual(end_resp.data["status"], ConsultationSession.Status.COMPLETED)

        # Now user can create a new session after completion
        self.client.force_authenticate(user=self.user)
        new_session = self.client.post(
            reverse("session-list-create"),
            {"per_minute_cost": "10.00"},
            format="json",
        )
        self.assertEqual(new_session.status_code, status.HTTP_201_CREATED)

    def test_authorization_and_non_provider_assignment_rejected(self):
        self._recharge_user(self.user, "100.00")
        self.client.force_authenticate(user=self.user)
        create_resp = self.client.post(
            reverse("session-list-create"),
            {"per_minute_cost": "10.00"},
            format="json",
        )
        session_id = create_resp.data["id"]

        # Assigning a USER role instead of PROVIDER returns 400
        bad_assign = self.client.post(
            reverse("session-assign-provider", kwargs={"session_id": session_id}),
            {"provider_id": self.other_user.id},
            format="json",
        )
        self.assertEqual(bad_assign.status_code, status.HTTP_400_BAD_REQUEST)

        # Another user cannot assign provider on Alice's session
        self.client.force_authenticate(user=self.other_user)
        forbidden_assign = self.client.post(
            reverse("session-assign-provider", kwargs={"session_id": session_id}),
            {"provider_id": self.provider.id},
            format="json",
        )
        self.assertEqual(forbidden_assign.status_code, status.HTTP_403_FORBIDDEN)

        # Assign real provider, then check another provider cannot accept it
        self.client.force_authenticate(user=self.user)
        self.client.post(
            reverse("session-assign-provider", kwargs={"session_id": session_id}),
            {"provider_id": self.provider.id},
            format="json",
        )

        self.client.force_authenticate(user=self.other_provider)
        forbidden_accept = self.client.post(
            reverse("session-accept", kwargs={"session_id": session_id}),
            format="json",
        )
        self.assertEqual(forbidden_accept.status_code, status.HTTP_403_FORBIDDEN)

        # Another user cannot view Alice's session detail or see it in list
        self.client.force_authenticate(user=self.other_user)
        forbidden_detail = self.client.get(
            reverse("session-detail", kwargs={"session_id": session_id}),
        )
        self.assertEqual(forbidden_detail.status_code, status.HTTP_403_FORBIDDEN)
        other_list = self.client.get(reverse("session-list-create"))
        self.assertEqual(other_list.status_code, status.HTTP_200_OK)
        self.assertEqual(len(other_list.data), 0)

        # Assigned provider accepts, then another provider cannot end it
        self.client.force_authenticate(user=self.provider)
        self.client.post(
            reverse("session-accept", kwargs={"session_id": session_id}),
            format="json",
        )
        self.client.force_authenticate(user=self.user)
        self.client.post(
            reverse("session-start", kwargs={"session_id": session_id}),
            format="json",
        )
        self.client.force_authenticate(user=self.other_provider)
        forbidden_provider_end = self.client.post(
            reverse("session-provider-end", kwargs={"session_id": session_id}),
            format="json",
        )
        self.assertEqual(forbidden_provider_end.status_code, status.HTTP_403_FORBIDDEN)

    def test_invalid_session_costs_and_cost_immutable_after_start(self):
        self._recharge_user(self.user, "100.00")
        self.client.force_authenticate(user=self.user)

        for bad_cost in ("0.00", "-10.00", "12.345"):
            resp = self.client.post(
                reverse("session-list-create"),
                {"per_minute_cost": bad_cost},
                format="json",
            )
            self.assertEqual(resp.status_code, status.HTTP_400_BAD_REQUEST)

        session_id = self._prepare_accepted_session(per_minute_cost="10.00")
        self.client.force_authenticate(user=self.user)
        start_resp = self.client.post(
            reverse("session-start", kwargs={"session_id": session_id}),
            format="json",
        )
        self.assertEqual(start_resp.status_code, status.HTTP_200_OK)
        original_start_time = start_resp.data["start_time"]

        # Repeated start attempt (even with a new per_minute_cost) returns 400 and keeps rate
        repeat_start = self.client.post(
            reverse("session-start", kwargs={"session_id": session_id}),
            {"per_minute_cost": "25.00"},
            format="json",
        )
        self.assertEqual(repeat_start.status_code, status.HTTP_400_BAD_REQUEST)

        session = ConsultationSession.objects.get(pk=session_id)
        self.assertEqual(session.per_minute_cost, Decimal("10.00"))
        self.assertEqual(session.start_time.isoformat().replace("+00:00", "Z"), original_start_time)

    def test_repeated_accept_end_and_billing_after_completion_rejected(self):
        self._recharge_user(self.user, "100.00")
        session_id = self._prepare_accepted_session(per_minute_cost="10.00")

        # Repeated accept returns 400
        self.client.force_authenticate(user=self.provider)
        repeat_accept = self.client.post(
            reverse("session-accept", kwargs={"session_id": session_id}),
            format="json",
        )
        self.assertEqual(repeat_accept.status_code, status.HTTP_400_BAD_REQUEST)

        # Start and end session
        self.client.force_authenticate(user=self.user)
        self.client.post(
            reverse("session-start", kwargs={"session_id": session_id}),
            format="json",
        )
        first_end = self.client.post(
            reverse("session-user-end", kwargs={"session_id": session_id}),
            format="json",
        )
        self.assertEqual(first_end.status_code, status.HTTP_200_OK)

        # Repeated end returns 400
        repeat_end = self.client.post(
            reverse("session-user-end", kwargs={"session_id": session_id}),
            format="json",
        )
        self.assertEqual(repeat_end.status_code, status.HTTP_400_BAD_REQUEST)

        # Provider end after completion returns 400
        self.client.force_authenticate(user=self.provider)
        provider_end_after = self.client.post(
            reverse("session-provider-end", kwargs={"session_id": session_id}),
            format="json",
        )
        self.assertEqual(provider_end_after.status_code, status.HTTP_400_BAD_REQUEST)

        # Billing after completion returns 400 and does not charge wallet
        session = ConsultationSession.objects.get(pk=session_id)
        session.start_time = timezone.now() - timedelta(minutes=3)
        session.save(update_fields=["start_time"])

        self.client.force_authenticate(user=self.user)
        bill_after = self.client.post(
            reverse("session-bill", kwargs={"session_id": session_id}),
            format="json",
        )
        self.assertEqual(bill_after.status_code, status.HTTP_400_BAD_REQUEST)
        self.user.wallet.refresh_from_db()
        self.assertEqual(self.user.wallet.balance, Decimal("100.00"))

    def test_partial_minutes_and_mid_session_recharge(self):
        self._recharge_user(self.user, "50.00")
        session_id = self._prepare_accepted_session(per_minute_cost="10.00")

        self.client.force_authenticate(user=self.user)
        self.client.post(
            reverse("session-start", kwargs={"session_id": session_id}),
            format="json",
        )

        # 59 seconds elapsed -> 0 completed minutes billed
        session = ConsultationSession.objects.get(pk=session_id)
        session.start_time = timezone.now() - timedelta(seconds=59)
        session.save(update_fields=["start_time"])

        bill_0 = self.client.post(
            reverse("session-bill", kwargs={"session_id": session_id}),
            format="json",
        )
        self.assertEqual(bill_0.status_code, status.HTTP_200_OK)
        self.assertEqual(bill_0.data["newly_billed_minutes"], 0)
        self.assertEqual(Decimal(bill_0.data["wallet_balance"]), Decimal("50.00"))

        # 119 seconds elapsed -> 1 completed minute billed
        session.start_time = timezone.now() - timedelta(seconds=119)
        session.save(update_fields=["start_time"])
        bill_1 = self.client.post(
            reverse("session-bill", kwargs={"session_id": session_id}),
            format="json",
        )
        self.assertEqual(bill_1.status_code, status.HTTP_200_OK)
        self.assertEqual(bill_1.data["newly_billed_minutes"], 1)
        self.assertEqual(Decimal(bill_1.data["wallet_balance"]), Decimal("40.00"))

        # User recharges mid-session (+30.00 -> 70.00 total) and 6 minutes total elapse
        self._recharge_user(self.user, "30.00")
        session.start_time = timezone.now() - timedelta(minutes=6, seconds=15)
        session.save(update_fields=["start_time"])

        bill_remaining = self.client.post(
            reverse("session-bill", kwargs={"session_id": session_id}),
            format="json",
        )
        self.assertEqual(bill_remaining.status_code, status.HTTP_200_OK)
        self.assertFalse(bill_remaining.data["auto_ended"])
        self.assertEqual(bill_remaining.data["newly_billed_minutes"], 5)
        self.assertEqual(Decimal(bill_remaining.data["wallet_balance"]), Decimal("20.00"))

        # Manual end after 6m 15s keeps billed_minutes=6 and exact wallet deduction
        end_resp = self.client.post(
            reverse("session-user-end", kwargs={"session_id": session_id}),
            format="json",
        )
        self.assertEqual(end_resp.status_code, status.HTTP_200_OK)
        self.assertEqual(end_resp.data["billed_minutes"], 6)
        self.assertEqual(Decimal(end_resp.data["total_amount_charged"]), Decimal("60.00"))

    def test_database_constraint_blocks_multiple_active_sessions(self):
        ConsultationSession.objects.create(
            user=self.user,
            per_minute_cost=Decimal("10.00"),
            status=ConsultationSession.Status.UNASSIGNED,
        )
        with self.assertRaises(IntegrityError):
            ConsultationSession.objects.create(
                user=self.user,
                per_minute_cost=Decimal("10.00"),
                status=ConsultationSession.Status.UNASSIGNED,
            )

    def test_user_end_settles_three_unbilled_completed_minutes_without_partial(self):
        """Scenario A: User ends after 3m45s without prior billing -> charges exactly 3 minutes."""
        self._recharge_user(self.user, "100.00")
        session_id = self._prepare_accepted_session(per_minute_cost="10.00")

        self.client.force_authenticate(user=self.user)
        start_resp = self.client.post(
            reverse("session-start", kwargs={"session_id": session_id}),
            format="json",
        )
        self.assertEqual(start_resp.status_code, status.HTTP_200_OK)

        session = ConsultationSession.objects.get(pk=session_id)
        session.start_time = timezone.now() - timedelta(minutes=3, seconds=45)
        session.save(update_fields=["start_time"])

        end_resp = self.client.post(
            reverse("session-user-end", kwargs={"session_id": session_id}),
            {"reason": "user_finished_early"},
            format="json",
        )
        self.assertEqual(end_resp.status_code, status.HTTP_200_OK)
        self.assertEqual(end_resp.data["status"], ConsultationSession.Status.COMPLETED)
        self.assertEqual(end_resp.data["ended_by"], ConsultationSession.EndedBy.USER)
        self.assertEqual(end_resp.data["ending_reason"], "user_finished_early")
        self.assertEqual(end_resp.data["billed_minutes"], 3)
        self.assertEqual(Decimal(end_resp.data["total_amount_charged"]), Decimal("30.00"))
        self.assertIsNotNone(end_resp.data["end_time"])

        session.refresh_from_db()
        self.assertEqual(session.status, ConsultationSession.Status.COMPLETED)
        self.assertEqual(session.billed_minutes, 3)
        self.assertEqual(session.total_amount_charged, Decimal("30.00"))
        self.assertEqual(session.ended_by, ConsultationSession.EndedBy.USER)
        self.assertEqual(session.ending_reason, "user_finished_early")
        self.assertIsNotNone(session.end_time)

        self.user.wallet.refresh_from_db()
        self.assertEqual(self.user.wallet.balance, Decimal("70.00"))

    def test_provider_end_settles_two_unbilled_completed_minutes_without_partial(self):
        """Scenario B: Provider ends after 2m50s without prior billing -> charges exactly 2 minutes."""
        self._recharge_user(self.user, "100.00")
        session_id = self._prepare_accepted_session(per_minute_cost="10.00")

        self.client.force_authenticate(user=self.user)
        start_resp = self.client.post(
            reverse("session-start", kwargs={"session_id": session_id}),
            format="json",
        )
        self.assertEqual(start_resp.status_code, status.HTTP_200_OK)

        session = ConsultationSession.objects.get(pk=session_id)
        session.start_time = timezone.now() - timedelta(minutes=2, seconds=50)
        session.save(update_fields=["start_time"])

        self.client.force_authenticate(user=self.provider)
        end_resp = self.client.post(
            reverse("session-provider-end", kwargs={"session_id": session_id}),
            {"reason": "provider_completed"},
            format="json",
        )
        self.assertEqual(end_resp.status_code, status.HTTP_200_OK)
        self.assertEqual(end_resp.data["status"], ConsultationSession.Status.COMPLETED)
        self.assertEqual(end_resp.data["ended_by"], ConsultationSession.EndedBy.PROVIDER)
        self.assertEqual(end_resp.data["ending_reason"], "provider_completed")
        self.assertEqual(end_resp.data["billed_minutes"], 2)
        self.assertEqual(Decimal(end_resp.data["total_amount_charged"]), Decimal("20.00"))
        self.assertIsNotNone(end_resp.data["end_time"])

        session.refresh_from_db()
        self.assertEqual(session.status, ConsultationSession.Status.COMPLETED)
        self.assertEqual(session.billed_minutes, 2)
        self.assertEqual(session.total_amount_charged, Decimal("20.00"))
        self.assertEqual(session.ended_by, ConsultationSession.EndedBy.PROVIDER)
        self.assertEqual(session.ending_reason, "provider_completed")
        self.assertIsNotNone(session.end_time)

        self.user.wallet.refresh_from_db()
        self.assertEqual(self.user.wallet.balance, Decimal("80.00"))

    def test_repeated_billing_and_ending_never_creates_duplicate_charges(self):
        """Billing 2 mins, billing again, then ending at 3m25s charges 3 mins total once."""
        self._recharge_user(self.user, "100.00")
        session_id = self._prepare_accepted_session(per_minute_cost="10.00")

        self.client.force_authenticate(user=self.user)
        self.client.post(
            reverse("session-start", kwargs={"session_id": session_id}),
            format="json",
        )

        session = ConsultationSession.objects.get(pk=session_id)
        session.start_time = timezone.now() - timedelta(minutes=2, seconds=10)
        session.save(update_fields=["start_time"])

        bill_1 = self.client.post(
            reverse("session-bill", kwargs={"session_id": session_id}),
            format="json",
        )
        self.assertEqual(bill_1.status_code, status.HTTP_200_OK)
        self.assertEqual(bill_1.data["newly_billed_minutes"], 2)
        self.assertEqual(Decimal(bill_1.data["wallet_balance"]), Decimal("80.00"))

        bill_repeat = self.client.post(
            reverse("session-bill", kwargs={"session_id": session_id}),
            format="json",
        )
        self.assertEqual(bill_repeat.status_code, status.HTTP_200_OK)
        self.assertEqual(bill_repeat.data["newly_billed_minutes"], 0)
        self.assertEqual(Decimal(bill_repeat.data["wallet_balance"]), Decimal("80.00"))

        # Advance to 3m25s and end manually -> only the 1 remaining unbilled minute is charged
        session.start_time = timezone.now() - timedelta(minutes=3, seconds=25)
        session.save(update_fields=["start_time"])

        end_resp = self.client.post(
            reverse("session-user-end", kwargs={"session_id": session_id}),
            format="json",
        )
        self.assertEqual(end_resp.status_code, status.HTTP_200_OK)
        self.assertEqual(end_resp.data["billed_minutes"], 3)
        self.assertEqual(Decimal(end_resp.data["total_amount_charged"]), Decimal("30.00"))
        self.assertEqual(end_resp.data["ended_by"], ConsultationSession.EndedBy.USER)
        self.assertEqual(end_resp.data["ending_reason"], "ended_by_user")
        self.assertIsNotNone(end_resp.data["end_time"])

        # Subsequent end or bill attempts are rejected with no extra charge
        repeat_end = self.client.post(
            reverse("session-user-end", kwargs={"session_id": session_id}),
            format="json",
        )
        self.assertEqual(repeat_end.status_code, status.HTTP_400_BAD_REQUEST)

        repeat_bill = self.client.post(
            reverse("session-bill", kwargs={"session_id": session_id}),
            format="json",
        )
        self.assertEqual(repeat_bill.status_code, status.HTTP_400_BAD_REQUEST)

        self.user.wallet.refresh_from_db()
        self.assertEqual(self.user.wallet.balance, Decimal("70.00"))

    def test_immediate_insufficient_balance_auto_ends_after_fifth_minute(self):
        """Scenario C: Wallet 55, cost 10 -> after 5 completed mins, balance is 5 < 10 so auto-ends immediately."""
        self._recharge_user(self.user, "55.00")
        session_id = self._prepare_accepted_session(per_minute_cost="10.00")

        self.client.force_authenticate(user=self.user)
        self.client.post(
            reverse("session-start", kwargs={"session_id": session_id}),
            format="json",
        )

        # Exactly 5 completed minutes (not 6)
        session = ConsultationSession.objects.get(pk=session_id)
        session.start_time = timezone.now() - timedelta(minutes=5)
        session.save(update_fields=["start_time"])

        bill_resp = self.client.post(
            reverse("session-bill", kwargs={"session_id": session_id}),
            format="json",
        )
        self.assertEqual(bill_resp.status_code, status.HTTP_200_OK)
        self.assertTrue(bill_resp.data["auto_ended"])
        self.assertEqual(bill_resp.data["newly_billed_minutes"], 5)
        self.assertEqual(Decimal(bill_resp.data["amount_charged_now"]), Decimal("50.00"))
        self.assertEqual(Decimal(bill_resp.data["wallet_balance"]), Decimal("5.00"))

        session.refresh_from_db()
        self.assertEqual(session.status, ConsultationSession.Status.COMPLETED)
        self.assertEqual(session.ended_by, ConsultationSession.EndedBy.SYSTEM)
        self.assertEqual(session.ending_reason, "insufficient_balance")
        self.assertEqual(session.billed_minutes, 5)
        self.assertEqual(session.total_amount_charged, Decimal("50.00"))
        self.assertIsNotNone(session.end_time)

        self.user.wallet.refresh_from_db()
        self.assertEqual(self.user.wallet.balance, Decimal("5.00"))

    def test_manual_end_insufficient_balance_precedence_for_user_and_provider(self):
        """If wallet cannot cover next minute during manual end, system termination takes precedence."""
        # Case 1: User ends at 5m10s with 55.00 balance (10.00/min)
        self._recharge_user(self.user, "55.00")
        session_id = self._prepare_accepted_session(per_minute_cost="10.00")

        self.client.force_authenticate(user=self.user)
        self.client.post(
            reverse("session-start", kwargs={"session_id": session_id}),
            format="json",
        )
        session = ConsultationSession.objects.get(pk=session_id)
        session.start_time = timezone.now() - timedelta(minutes=5, seconds=10)
        session.save(update_fields=["start_time"])

        end_resp = self.client.post(
            reverse("session-user-end", kwargs={"session_id": session_id}),
            {"reason": "user_tried_to_end"},
            format="json",
        )
        self.assertEqual(end_resp.status_code, status.HTTP_200_OK)
        self.assertEqual(end_resp.data["status"], ConsultationSession.Status.COMPLETED)
        self.assertEqual(end_resp.data["ended_by"], ConsultationSession.EndedBy.SYSTEM)
        self.assertEqual(end_resp.data["ending_reason"], "insufficient_balance")
        self.assertEqual(end_resp.data["billed_minutes"], 5)
        self.assertEqual(Decimal(end_resp.data["total_amount_charged"]), Decimal("50.00"))
        self.assertIsNotNone(end_resp.data["end_time"])

        self.user.wallet.refresh_from_db()
        self.assertEqual(self.user.wallet.balance, Decimal("5.00"))

        # Case 2: Provider ends at 5m05s with 50.00 balance (exact depletion to 0.00)
        self._recharge_user(self.other_user, "50.00")
        self.client.force_authenticate(user=self.other_user)
        s2_resp = self.client.post(
            reverse("session-list-create"),
            {"per_minute_cost": "10.00"},
            format="json",
        )
        s2_id = s2_resp.data["id"]
        self.client.post(
            reverse("session-assign-provider", kwargs={"session_id": s2_id}),
            {"provider_id": self.provider.id},
            format="json",
        )
        self.client.force_authenticate(user=self.provider)
        self.client.post(
            reverse("session-accept", kwargs={"session_id": s2_id}),
            format="json",
        )
        self.client.force_authenticate(user=self.other_user)
        self.client.post(
            reverse("session-start", kwargs={"session_id": s2_id}),
            format="json",
        )
        s2 = ConsultationSession.objects.get(pk=s2_id)
        s2.start_time = timezone.now() - timedelta(minutes=5, seconds=5)
        s2.save(update_fields=["start_time"])

        self.client.force_authenticate(user=self.provider)
        pend_resp = self.client.post(
            reverse("session-provider-end", kwargs={"session_id": s2_id}),
            {"reason": "provider_tried_to_end"},
            format="json",
        )
        self.assertEqual(pend_resp.status_code, status.HTTP_200_OK)
        self.assertEqual(pend_resp.data["status"], ConsultationSession.Status.COMPLETED)
        self.assertEqual(pend_resp.data["ended_by"], ConsultationSession.EndedBy.SYSTEM)
        self.assertEqual(pend_resp.data["ending_reason"], "insufficient_balance")
        self.assertEqual(pend_resp.data["billed_minutes"], 5)
        self.assertEqual(Decimal(pend_resp.data["total_amount_charged"]), Decimal("50.00"))
        self.assertIsNotNone(pend_resp.data["end_time"])

        self.other_user.wallet.refresh_from_db()
        self.assertEqual(self.other_user.wallet.balance, Decimal("0.00"))

    def test_partial_minutes_only_remain_uncharged_on_manual_end(self):
        """Ending after 0m45s or 1m30s leaves partial seconds uncharged."""
        self._recharge_user(self.user, "100.00")
        session_id = self._prepare_accepted_session(per_minute_cost="10.00")

        self.client.force_authenticate(user=self.user)
        self.client.post(
            reverse("session-start", kwargs={"session_id": session_id}),
            format="json",
        )

        session = ConsultationSession.objects.get(pk=session_id)
        session.start_time = timezone.now() - timedelta(seconds=45)
        session.save(update_fields=["start_time"])

        end_resp = self.client.post(
            reverse("session-user-end", kwargs={"session_id": session_id}),
            format="json",
        )
        self.assertEqual(end_resp.status_code, status.HTTP_200_OK)
        self.assertEqual(end_resp.data["billed_minutes"], 0)
        self.assertEqual(Decimal(end_resp.data["total_amount_charged"]), Decimal("0.00"))
        self.assertEqual(end_resp.data["ended_by"], ConsultationSession.EndedBy.USER)
        self.user.wallet.refresh_from_db()
        self.assertEqual(self.user.wallet.balance, Decimal("100.00"))

    def test_nonexistent_session_and_invalid_payloads_return_expected_errors(self):
        self.client.force_authenticate(user=self.user)

        missing_detail = self.client.get(reverse("session-detail", kwargs={"session_id": 99999}))
        self.assertEqual(missing_detail.status_code, status.HTTP_404_NOT_FOUND)

        missing_bill = self.client.post(reverse("session-bill", kwargs={"session_id": 99999}), format="json")
        self.assertEqual(missing_bill.status_code, status.HTTP_404_NOT_FOUND)

        missing_end = self.client.post(reverse("session-user-end", kwargs={"session_id": 99999}), format="json")
        self.assertEqual(missing_end.status_code, status.HTTP_404_NOT_FOUND)

        # Create session and test invalid assign payload
        create_resp = self.client.post(
            reverse("session-list-create"),
            {"per_minute_cost": "10.00"},
            format="json",
        )
        sid = create_resp.data["id"]

        bad_assign_empty = self.client.post(
            reverse("session-assign-provider", kwargs={"session_id": sid}),
            {},
            format="json",
        )
        self.assertEqual(bad_assign_empty.status_code, status.HTTP_400_BAD_REQUEST)

        bad_assign_missing = self.client.post(
            reverse("session-assign-provider", kwargs={"session_id": sid}),
            {"provider_id": 99999},
            format="json",
        )
        self.assertEqual(bad_assign_missing.status_code, status.HTTP_404_NOT_FOUND)

    def test_transaction_rollback_on_failure_preserves_wallet_and_session(self):
        """Atomic transaction rolls back wallet deduction if saving session fails mid-billing."""
        self._recharge_user(self.user, "100.00")
        session_id = self._prepare_accepted_session(per_minute_cost="10.00")

        self.client.force_authenticate(user=self.user)
        self.client.post(
            reverse("session-start", kwargs={"session_id": session_id}),
            format="json",
        )
        session = ConsultationSession.objects.get(pk=session_id)
        session.start_time = timezone.now() - timedelta(minutes=2, seconds=5)
        session.save(update_fields=["start_time"])

        with patch.object(ConsultationSession, "save", side_effect=RuntimeError("simulated DB failure")):
            with self.assertRaises(RuntimeError):
                from consultations.services import bill_session

                bill_session(session_id=session_id, actor=self.user)

        self.user.wallet.refresh_from_db()
        session.refresh_from_db()
        self.assertEqual(self.user.wallet.balance, Decimal("100.00"))
        self.assertEqual(session.billed_minutes, 0)
        self.assertEqual(session.total_amount_charged, Decimal("0.00"))
        self.assertEqual(session.status, ConsultationSession.Status.IN_PROGRESS)
