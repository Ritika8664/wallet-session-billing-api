import uuid
from decimal import Decimal

from django.db import IntegrityError, transaction

from config.exceptions import (
    BusinessRuleError,
    InsufficientBalanceError,
    ResourceNotFoundError,
)
from wallet.models import RechargeTransaction, Wallet

MINIMUM_SESSION_START_MINUTES = 5


def get_wallet_for_user(user) -> Wallet:
    """Return the user's single wallet."""
    wallet, _ = Wallet.objects.get_or_create(user=user)
    return wallet


def lock_user_wallet(user) -> Wallet:
    """Lock and return the user's wallet inside an active transaction."""
    try:
        return Wallet.objects.select_for_update().get(user=user)
    except Wallet.DoesNotExist:
        wallet, _ = Wallet.objects.get_or_create(user=user)
        return Wallet.objects.select_for_update().get(pk=wallet.pk)


def initiate_recharge(*, user, amount: Decimal, reference: str | None = None) -> RechargeTransaction:
    """Create a pending recharge transaction with a unique reference."""
    if amount <= Decimal("0.00"):
        raise BusinessRuleError("Recharge amount must be greater than zero.")

    txn_reference = (reference or "").strip() or f"RCH-{uuid.uuid4().hex[:16].upper()}"
    if RechargeTransaction.objects.filter(reference=txn_reference).exists():
        raise BusinessRuleError("A recharge transaction with this reference already exists.")

    try:
        return RechargeTransaction.objects.create(
            user=user,
            amount=amount,
            reference=txn_reference,
            status=RechargeTransaction.Status.PENDING,
        )
    except IntegrityError as exc:
        raise BusinessRuleError("A recharge transaction with this reference already exists.") from exc


def process_recharge_callback(
    *, reference: str, callback_status: str
) -> tuple[RechargeTransaction, bool, Decimal]:
    """
    Process a mock payment gateway callback idempotently.

    Returns (recharge_transaction, already_processed, wallet_balance).
    """
    if callback_status not in (
        RechargeTransaction.Status.SUCCESS,
        RechargeTransaction.Status.FAILED,
    ):
        raise BusinessRuleError("Callback status must be 'success' or 'failed'.")

    with transaction.atomic():
        try:
            recharge = RechargeTransaction.objects.select_for_update().get(
                reference=reference
            )
        except RechargeTransaction.DoesNotExist as exc:
            raise ResourceNotFoundError(
                f"Recharge transaction with reference '{reference}' was not found."
            ) from exc

        wallet = lock_user_wallet(recharge.user)

        # Idempotency: once terminal (success or failed), never re-process or re-credit.
        if recharge.status != RechargeTransaction.Status.PENDING:
            return recharge, True, wallet.balance

        if callback_status == RechargeTransaction.Status.SUCCESS:
            wallet.balance += recharge.amount
            wallet.save(update_fields=["balance", "updated_at"])
            recharge.status = RechargeTransaction.Status.SUCCESS
        else:
            recharge.status = RechargeTransaction.Status.FAILED

        recharge.save(update_fields=["status", "updated_at"])
        return recharge, False, wallet.balance


def ensure_sufficient_balance_to_start(*, wallet: Wallet, per_minute_cost: Decimal) -> None:
    """Ensure wallet covers at least 5 minutes at the session's per-minute rate."""
    required_balance = per_minute_cost * Decimal(MINIMUM_SESSION_START_MINUTES)
    if wallet.balance < required_balance:
        raise InsufficientBalanceError(
            f"Insufficient wallet balance to start session. "
            f"Minimum required is {required_balance:.2f} (5 x {per_minute_cost:.2f}), "
            f"current balance is {wallet.balance:.2f}."
        )


def deduct_from_locked_wallet(*, wallet: Wallet, amount: Decimal) -> None:
    """Deduct a positive amount from an already-locked wallet without going negative."""
    if amount <= Decimal("0.00"):
        raise BusinessRuleError("Deduction amount must be greater than zero.")
    if wallet.balance < amount:
        raise InsufficientBalanceError("Wallet balance is insufficient for deduction.")
    wallet.balance -= amount
    wallet.save(update_fields=["balance", "updated_at"])
