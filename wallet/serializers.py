from decimal import Decimal

from rest_framework import serializers

from wallet.models import RechargeTransaction, Wallet


class WalletSerializer(serializers.ModelSerializer):
    """Serialize the user's wallet balance."""

    user_id = serializers.IntegerField(source="user.id", read_only=True)
    username = serializers.CharField(source="user.username", read_only=True)

    class Meta:
        model = Wallet
        fields = ("id", "user_id", "username", "balance", "updated_at")
        read_only_fields = fields


class RechargeInitiateSerializer(serializers.Serializer):
    """Validate payload for initiating a mock wallet recharge."""

    amount = serializers.DecimalField(
        max_digits=12,
        decimal_places=2,
        min_value=Decimal("0.01"),
    )
    reference = serializers.CharField(max_length=64, required=False, allow_blank=False)


class RechargeCallbackSerializer(serializers.Serializer):
    """Validate payload from the mock payment callback webhook."""

    reference = serializers.CharField(max_length=64)
    status = serializers.ChoiceField(
        choices=[
            RechargeTransaction.Status.SUCCESS,
            RechargeTransaction.Status.FAILED,
        ]
    )


class RechargeTransactionSerializer(serializers.ModelSerializer):
    """Serialize recharge transaction details."""

    user_id = serializers.IntegerField(source="user.id", read_only=True)

    class Meta:
        model = RechargeTransaction
        fields = (
            "id",
            "user_id",
            "amount",
            "reference",
            "status",
            "created_at",
            "updated_at",
        )
        read_only_fields = fields
