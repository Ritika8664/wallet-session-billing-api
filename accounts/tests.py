from decimal import Decimal

from django.db import IntegrityError
from django.urls import reverse
from rest_framework import status
from rest_framework.test import APITestCase

from accounts.models import User
from wallet.models import Wallet


class AuthenticationAndPermissionsTests(APITestCase):
    """Tests for user/provider registration, JWT login, wallet creation, and RBAC."""

    def test_register_user_and_provider_creates_wallets_and_tokens(self):
        user_resp = self.client.post(
            reverse("auth-register"),
            {
                "username": "alice",
                "email": "alice@example.com",
                "password": "password123",
                "role": User.Role.USER,
            },
            format="json",
        )
        self.assertEqual(user_resp.status_code, status.HTTP_201_CREATED)
        self.assertEqual(user_resp.data["user"]["role"], User.Role.USER)
        self.assertIn("access", user_resp.data["tokens"])
        self.assertIn("refresh", user_resp.data["tokens"])

        provider_resp = self.client.post(
            reverse("auth-register"),
            {
                "username": "dr_bob",
                "email": "bob@example.com",
                "password": "password123",
                "role": User.Role.PROVIDER,
            },
            format="json",
        )
        self.assertEqual(provider_resp.status_code, status.HTTP_201_CREATED)
        self.assertEqual(provider_resp.data["user"]["role"], User.Role.PROVIDER)

        alice = User.objects.get(username="alice")
        bob = User.objects.get(username="dr_bob")
        self.assertEqual(Wallet.objects.filter(user=alice).count(), 1)
        self.assertEqual(Wallet.objects.filter(user=bob).count(), 1)
        self.assertEqual(alice.wallet.balance, Decimal("0.00"))
        self.assertEqual(bob.wallet.balance, Decimal("0.00"))

    def test_login_and_me_endpoint(self):
        User.objects.create_user(
            username="alice",
            email="alice@example.com",
            password="password123",
            role=User.Role.USER,
        )

        # Unauthenticated access to /me/ is rejected
        unauth_resp = self.client.get(reverse("auth-me"))
        self.assertEqual(unauth_resp.status_code, status.HTTP_401_UNAUTHORIZED)

        # Invalid password fails
        bad_login = self.client.post(
            reverse("auth-login"),
            {"username": "alice", "password": "wrongpassword"},
            format="json",
        )
        self.assertEqual(bad_login.status_code, status.HTTP_401_UNAUTHORIZED)

        # Valid login returns JWT tokens and user details
        login_resp = self.client.post(
            reverse("auth-login"),
            {"username": "alice", "password": "password123"},
            format="json",
        )
        self.assertEqual(login_resp.status_code, status.HTTP_200_OK)
        access_token = login_resp.data["access"]
        refresh_token = login_resp.data["refresh"]
        self.assertEqual(login_resp.data["user"]["role"], User.Role.USER)

        self.client.credentials(HTTP_AUTHORIZATION=f"Bearer {access_token}")
        me_resp = self.client.get(reverse("auth-me"))
        self.assertEqual(me_resp.status_code, status.HTTP_200_OK)
        self.assertEqual(me_resp.data["username"], "alice")

        # Refresh token returns new access token
        self.client.credentials()
        refresh_resp = self.client.post(
            reverse("auth-token-refresh"),
            {"refresh": refresh_token},
            format="json",
        )
        self.assertEqual(refresh_resp.status_code, status.HTTP_200_OK)
        self.assertIn("access", refresh_resp.data)

    def test_role_based_endpoint_restrictions(self):
        user = User.objects.create_user(
            username="customer",
            email="customer@example.com",
            password="password123",
            role=User.Role.USER,
        )
        provider = User.objects.create_user(
            username="provider",
            email="provider@example.com",
            password="password123",
            role=User.Role.PROVIDER,
        )

        # Provider cannot initiate wallet recharge or create session
        self.client.force_authenticate(user=provider)
        recharge_resp = self.client.post(
            reverse("wallet-recharge"),
            {"amount": "100.00"},
            format="json",
        )
        self.assertEqual(recharge_resp.status_code, status.HTTP_403_FORBIDDEN)

        create_session_resp = self.client.post(
            reverse("session-list-create"),
            {"per_minute_cost": "10.00"},
            format="json",
        )
        self.assertEqual(create_session_resp.status_code, status.HTTP_403_FORBIDDEN)

        # User cannot call provider-only endpoints (accept / provider-end)
        self.client.force_authenticate(user=user)
        accept_resp = self.client.post(
            reverse("session-accept", kwargs={"session_id": 1}),
            format="json",
        )
        self.assertEqual(accept_resp.status_code, status.HTTP_403_FORBIDDEN)

        provider_end_resp = self.client.post(
            reverse("session-provider-end", kwargs={"session_id": 1}),
            format="json",
        )
        self.assertEqual(provider_end_resp.status_code, status.HTTP_403_FORBIDDEN)

        # Provider cannot assign provider, start, or user-end a session
        self.client.force_authenticate(user=provider)
        for url_name in ("session-assign-provider", "session-start", "session-user-end"):
            resp = self.client.post(
                reverse(url_name, kwargs={"session_id": 1}),
                {"provider_id": provider.id},
                format="json",
            )
            self.assertEqual(resp.status_code, status.HTTP_403_FORBIDDEN)

    def test_duplicate_registration_and_one_wallet_per_user(self):
        user = User.objects.create_user(
            username="alice",
            email="alice@example.com",
            password="password123",
            role=User.Role.USER,
        )
        dup_resp = self.client.post(
            reverse("auth-register"),
            {
                "username": "alice",
                "email": "alice2@example.com",
                "password": "password123",
                "role": User.Role.USER,
            },
            format="json",
        )
        self.assertEqual(dup_resp.status_code, status.HTTP_400_BAD_REQUEST)

        with self.assertRaises(IntegrityError):
            Wallet.objects.create(user=user, balance=Decimal("10.00"))
