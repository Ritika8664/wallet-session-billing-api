from rest_framework import status
from rest_framework.permissions import AllowAny, IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from accounts.permissions import IsUserRole
from wallet.models import RechargeTransaction
from wallet.serializers import (
    RechargeCallbackSerializer,
    RechargeInitiateSerializer,
    RechargeTransactionSerializer,
    WalletSerializer,
)
from wallet.services import (
    get_wallet_for_user,
    initiate_recharge,
    process_recharge_callback,
)


class WalletDetailView(APIView):
    """Retrieve the authenticated user's wallet balance."""

    permission_classes = [IsAuthenticated]

    def get(self, request):
        wallet = get_wallet_for_user(request.user)
        return Response(WalletSerializer(wallet).data, status=status.HTTP_200_OK)


class RechargeInitiateView(APIView):
    """Initiate a pending wallet recharge transaction (USER role only)."""

    permission_classes = [IsUserRole]

    def post(self, request):
        serializer = RechargeInitiateSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)

        recharge = initiate_recharge(
            user=request.user,
            amount=serializer.validated_data["amount"],
            reference=serializer.validated_data.get("reference"),
        )
        return Response(
            RechargeTransactionSerializer(recharge).data,
            status=status.HTTP_201_CREATED,
        )


class RechargeCallbackView(APIView):
    """Mock payment webhook that idempotently settles a recharge transaction."""

    permission_classes = [AllowAny]

    def post(self, request):
        serializer = RechargeCallbackSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)

        recharge, already_processed = process_recharge_callback(
            reference=serializer.validated_data["reference"],
            callback_status=serializer.validated_data["status"],
        )
        wallet = get_wallet_for_user(recharge.user)

        return Response(
            {
                "transaction": RechargeTransactionSerializer(recharge).data,
                "already_processed": already_processed,
                "wallet_balance": str(wallet.balance),
            },
            status=status.HTTP_200_OK,
        )


class RechargeListView(APIView):
    """List the authenticated user's recharge transactions."""

    permission_classes = [IsAuthenticated]

    def get(self, request):
        txns = RechargeTransaction.objects.filter(user=request.user)
        return Response(
            RechargeTransactionSerializer(txns, many=True).data,
            status=status.HTTP_200_OK,
        )
