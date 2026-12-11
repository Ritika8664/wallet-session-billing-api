from decimal import Decimal

from django.conf import settings
from django.core.validators import MinValueValidator
from django.db import models
from django.db.models import Q


class ConsultationSession(models.Model):
    """Represents a 1:1 paid consultation session and its billing state."""

    class Status(models.TextChoices):
        UNASSIGNED = "unassigned", "Unassigned"
        ASSIGNED = "assigned", "Assigned"
        ACCEPTED_BY_PROVIDER = "accepted_by_provider", "Accepted by Provider"
        IN_PROGRESS = "in_progress", "In Progress"
        COMPLETED = "completed", "Completed"

    class EndedBy(models.TextChoices):
        USER = "user", "User"
        PROVIDER = "provider", "Provider"
        SYSTEM = "system", "System"

    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="user_sessions",
    )
    provider = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="provider_sessions",
    )
    per_minute_cost = models.DecimalField(
        max_digits=10,
        decimal_places=2,
        validators=[MinValueValidator(Decimal("0.01"))],
    )
    status = models.CharField(
        max_length=32,
        choices=Status.choices,
        default=Status.UNASSIGNED,
    )
    start_time = models.DateTimeField(null=True, blank=True)
    end_time = models.DateTimeField(null=True, blank=True)
    billed_minutes = models.PositiveIntegerField(default=0)
    total_amount_charged = models.DecimalField(
        max_digits=12,
        decimal_places=2,
        default=Decimal("0.00"),
        validators=[MinValueValidator(Decimal("0.00"))],
    )
    ended_by = models.CharField(
        max_length=20,
        choices=EndedBy.choices,
        null=True,
        blank=True,
    )
    ending_reason = models.CharField(max_length=100, blank=True, default="")
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-created_at", "-id"]
        constraints = [
            models.CheckConstraint(
                condition=Q(per_minute_cost__gt=Decimal("0.00")),
                name="session_per_minute_cost_positive",
            ),
            models.CheckConstraint(
                condition=Q(total_amount_charged__gte=Decimal("0.00")),
                name="session_total_charged_non_negative",
            ),
            models.UniqueConstraint(
                fields=["user"],
                condition=Q(
                    status__in=[
                        "unassigned",
                        "assigned",
                        "accepted_by_provider",
                        "in_progress",
                    ]
                ),
                name="unique_active_session_per_user",
            ),
        ]

    def __str__(self) -> str:
        return f"ConsultationSession(id={self.id}, status={self.status})"
