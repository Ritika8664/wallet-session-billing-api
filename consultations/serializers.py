from decimal import Decimal

from rest_framework import serializers

from consultations.models import ConsultationSession


class ConsultationSessionSerializer(serializers.ModelSerializer):
    """Full representation of a consultation session."""

    user_id = serializers.IntegerField(source="user.id", read_only=True)
    provider_id = serializers.IntegerField(source="provider.id", read_only=True, allow_null=True)

    class Meta:
        model = ConsultationSession
        fields = (
            "id",
            "user_id",
            "provider_id",
            "per_minute_cost",
            "status",
            "start_time",
            "end_time",
            "billed_minutes",
            "total_amount_charged",
            "ended_by",
            "ending_reason",
            "created_at",
            "updated_at",
        )
        read_only_fields = fields


class CreateSessionSerializer(serializers.Serializer):
    """Validate optional per-minute cost when creating a consultation session."""

    per_minute_cost = serializers.DecimalField(
        max_digits=10,
        decimal_places=2,
        min_value=Decimal("0.01"),
        required=False,
    )


class AssignProviderSerializer(serializers.Serializer):
    """Validate provider_id when assigning a provider to a session."""

    provider_id = serializers.IntegerField(min_value=1)


class StartSessionSerializer(serializers.Serializer):
    """Optional per_minute_cost override before locking the rate at session start."""

    per_minute_cost = serializers.DecimalField(
        max_digits=10,
        decimal_places=2,
        min_value=Decimal("0.01"),
        required=False,
    )


class EndSessionSerializer(serializers.Serializer):
    """Optional ending reason when user or provider ends a session."""

    reason = serializers.CharField(max_length=100, required=False, allow_blank=True)
