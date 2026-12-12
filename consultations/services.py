from datetime import timedelta
from decimal import Decimal

from django.conf import settings
from django.db import IntegrityError, transaction
from django.utils import timezone

from accounts.models import User
from config.exceptions import (
    BusinessRuleError,
    DomainPermissionError,
    InvalidStateTransitionError,
    ResourceNotFoundError,
)
from consultations.models import ConsultationSession
from wallet.services import (
    deduct_from_locked_wallet,
    ensure_sufficient_balance_to_start,
    lock_user_wallet,
)

ACTIVE_SESSION_STATUSES = (
    ConsultationSession.Status.UNASSIGNED,
    ConsultationSession.Status.ASSIGNED,
    ConsultationSession.Status.ACCEPTED_BY_PROVIDER,
    ConsultationSession.Status.IN_PROGRESS,
)

ALLOWED_TRANSITIONS = {
    ConsultationSession.Status.UNASSIGNED: {
        ConsultationSession.Status.ASSIGNED,
    },
    ConsultationSession.Status.ASSIGNED: {
        ConsultationSession.Status.ACCEPTED_BY_PROVIDER,
    },
    ConsultationSession.Status.ACCEPTED_BY_PROVIDER: {
        ConsultationSession.Status.IN_PROGRESS,
    },
    ConsultationSession.Status.IN_PROGRESS: {
        ConsultationSession.Status.COMPLETED,
    },
    ConsultationSession.Status.COMPLETED: set(),
}


def _assert_transition(session: ConsultationSession, target_status: str) -> None:
    """Validate session state transitions against the explicit state machine."""
    allowed = ALLOWED_TRANSITIONS.get(session.status, set())
    if target_status not in allowed:
        raise InvalidStateTransitionError(
            f"Invalid state transition: cannot move session from "
            f"'{session.status}' to '{target_status}'."
        )


def _get_locked_session(session_id: int) -> ConsultationSession:
    """Fetch a consultation session with a row lock inside a transaction."""
    try:
        return ConsultationSession.objects.select_for_update().get(pk=session_id)
    except ConsultationSession.DoesNotExist as exc:
        raise ResourceNotFoundError(f"Consultation session {session_id} not found.") from exc


def _complete_session(
    *,
    session: ConsultationSession,
    ended_by: str,
    ending_reason: str,
    end_time=None,
) -> ConsultationSession:
    """Transition an in-progress session to completed and record end metadata."""
    _assert_transition(session, ConsultationSession.Status.COMPLETED)
    session.status = ConsultationSession.Status.COMPLETED
    session.end_time = end_time or timezone.now()
    session.ended_by = ended_by
    session.ending_reason = ending_reason
    session.save(
        update_fields=[
            "status",
            "end_time",
            "ended_by",
            "ending_reason",
            "billed_minutes",
            "total_amount_charged",
            "updated_at",
        ]
    )
    return session


@transaction.atomic
def create_session(*, user: User, per_minute_cost: Decimal | None = None) -> ConsultationSession:
    """Create a new unassigned consultation session for a USER."""
    if user.role != User.Role.USER:
        raise DomainPermissionError("Only users with the USER role can create sessions.")

    # Serialize concurrent session creation attempts per user on row-locking DBs.
    lock_user_wallet(user)

    if ConsultationSession.objects.filter(
        user=user,
        status__in=ACTIVE_SESSION_STATUSES,
    ).exists():
        raise BusinessRuleError("User already has an active consultation session.")

    cost = per_minute_cost if per_minute_cost is not None else settings.DEFAULT_PER_MINUTE_COST
    if cost <= Decimal("0.00"):
        raise BusinessRuleError("per_minute_cost must be greater than zero.")

    try:
        return ConsultationSession.objects.create(
            user=user,
            per_minute_cost=cost,
            status=ConsultationSession.Status.UNASSIGNED,
        )
    except IntegrityError as exc:
        raise BusinessRuleError("User already has an active consultation session.") from exc


@transaction.atomic
def assign_provider(*, session_id: int, actor: User, provider_id: int) -> ConsultationSession:
    """Assign a PROVIDER user to an unassigned session."""
    session = _get_locked_session(session_id)

    if session.user_id != actor.id:
        raise DomainPermissionError("Only the session owner can assign a provider.")

    _assert_transition(session, ConsultationSession.Status.ASSIGNED)

    provider = User.objects.filter(pk=provider_id).first()
    if provider is None:
        raise ResourceNotFoundError(f"Provider user {provider_id} not found.")
    if provider.role != User.Role.PROVIDER:
        raise BusinessRuleError("Assigned user must have the PROVIDER role.")

    session.provider = provider
    session.status = ConsultationSession.Status.ASSIGNED
    session.save(update_fields=["provider", "status", "updated_at"])
    return session


@transaction.atomic
def accept_session(*, session_id: int, actor: User) -> ConsultationSession:
    """Allow the assigned PROVIDER to accept the session."""
    session = _get_locked_session(session_id)

    if session.provider_id != actor.id:
        raise DomainPermissionError("Only the assigned provider can accept this session.")

    _assert_transition(session, ConsultationSession.Status.ACCEPTED_BY_PROVIDER)

    session.status = ConsultationSession.Status.ACCEPTED_BY_PROVIDER
    session.save(update_fields=["status", "updated_at"])
    return session


@transaction.atomic
def start_session(
    *,
    session_id: int,
    actor: User,
    per_minute_cost: Decimal | None = None,
) -> ConsultationSession:
    """Start an accepted session after verifying balance >= 5 x per_minute_cost."""
    session = _get_locked_session(session_id)

    if session.user_id != actor.id:
        raise DomainPermissionError("Only the session owner can start this session.")

    _assert_transition(session, ConsultationSession.Status.IN_PROGRESS)

    if (
        ConsultationSession.objects.filter(
            user=actor,
            status=ConsultationSession.Status.IN_PROGRESS,
        )
        .exclude(pk=session.pk)
        .exists()
    ):
        raise BusinessRuleError("User already has an in-progress consultation session.")

    # Fix per-minute cost when session starts.
    if per_minute_cost is not None:
        if per_minute_cost <= Decimal("0.00"):
            raise BusinessRuleError("per_minute_cost must be greater than zero.")
        session.per_minute_cost = per_minute_cost

    wallet = lock_user_wallet(session.user)
    ensure_sufficient_balance_to_start(wallet=wallet, per_minute_cost=session.per_minute_cost)

    session.status = ConsultationSession.Status.IN_PROGRESS
    session.start_time = timezone.now()
    session.save(update_fields=["status", "start_time", "per_minute_cost", "updated_at"])
    return session


def _settle_in_progress_session(
    *,
    session: ConsultationSession,
    now,
) -> dict:
    """
    Settle all completed unbilled minutes on a locked in-progress session.

    Checks after every deduction (and if already below per-minute cost) whether
    the remaining wallet balance can cover the next minute. If not, immediately
    completes the session with ended_by='system' and ending_reason='insufficient_balance'.
    """
    wallet = lock_user_wallet(session.user)
    elapsed_completed_minutes = (
        max(0, (now - session.start_time) // timedelta(minutes=1))
        if session.start_time is not None
        else 0
    )
    unbilled_minutes = max(0, elapsed_completed_minutes - session.billed_minutes)

    newly_billed_minutes = 0
    amount_charged_now = Decimal("0.00")
    auto_ended = False

    if wallet.balance < session.per_minute_cost:
        _complete_session(
            session=session,
            ended_by=ConsultationSession.EndedBy.SYSTEM,
            ending_reason="insufficient_balance",
            end_time=now,
        )
        auto_ended = True
    else:
        for _ in range(unbilled_minutes):
            deduct_from_locked_wallet(wallet=wallet, amount=session.per_minute_cost)
            session.billed_minutes += 1
            session.total_amount_charged += session.per_minute_cost
            newly_billed_minutes += 1
            amount_charged_now += session.per_minute_cost

            if wallet.balance < session.per_minute_cost:
                _complete_session(
                    session=session,
                    ended_by=ConsultationSession.EndedBy.SYSTEM,
                    ending_reason="insufficient_balance",
                    end_time=now,
                )
                auto_ended = True
                break

    if newly_billed_minutes > 0 and not auto_ended:
        session.save(update_fields=["billed_minutes", "total_amount_charged", "updated_at"])

    return {
        "session": session,
        "newly_billed_minutes": newly_billed_minutes,
        "amount_charged_now": amount_charged_now,
        "auto_ended": auto_ended,
        "wallet_balance": wallet.balance,
    }


def _end_session_manually(
    *,
    session: ConsultationSession,
    ended_by: str,
    ending_reason: str,
) -> ConsultationSession:
    """Settle completed unbilled minutes before manually completing an in-progress session."""
    _assert_transition(session, ConsultationSession.Status.COMPLETED)
    now = timezone.now()
    settlement = _settle_in_progress_session(session=session, now=now)
    if settlement["auto_ended"]:
        return settlement["session"]

    return _complete_session(
        session=session,
        ended_by=ended_by,
        ending_reason=ending_reason,
        end_time=now,
    )


@transaction.atomic
def end_session_by_user(
    *, session_id: int, actor: User, reason: str | None = None
) -> ConsultationSession:
    """Allow the session owner (USER) to end an in-progress session."""
    session = _get_locked_session(session_id)

    if session.user_id != actor.id:
        raise DomainPermissionError("Only the session owner can end this session.")

    ending_reason = (reason or "").strip() or "ended_by_user"
    return _end_session_manually(
        session=session,
        ended_by=ConsultationSession.EndedBy.USER,
        ending_reason=ending_reason,
    )


@transaction.atomic
def end_session_by_provider(
    *, session_id: int, actor: User, reason: str | None = None
) -> ConsultationSession:
    """Allow the assigned PROVIDER to end an in-progress session."""
    session = _get_locked_session(session_id)

    if session.provider_id != actor.id:
        raise DomainPermissionError("Only the assigned provider can end this session.")

    ending_reason = (reason or "").strip() or "ended_by_provider"
    return _end_session_manually(
        session=session,
        ended_by=ConsultationSession.EndedBy.PROVIDER,
        ending_reason=ending_reason,
    )


@transaction.atomic
def bill_session(*, session_id: int, actor: User) -> dict:
    """
    Bill completed elapsed minutes synchronously and idempotently.

    - Charges once per completed 60-second minute since start_time.
    - Never charges the same minute twice.
    - After every deduction, checks if the wallet can cover the next minute; if not,
      immediately completes the session with ended_by='system' and
      ending_reason='insufficient_balance'.
    """
    session = _get_locked_session(session_id)

    if actor.id not in (session.user_id, session.provider_id):
        raise DomainPermissionError("Only session participants can trigger billing.")

    if session.status != ConsultationSession.Status.IN_PROGRESS:
        raise InvalidStateTransitionError(
            f"Cannot bill session in '{session.status}' status. "
            f"Session must be 'in_progress'."
        )

    return _settle_in_progress_session(session=session, now=timezone.now())


def get_session_for_participant(*, session_id: int, actor: User) -> ConsultationSession:
    """Fetch a session ensuring the requesting user is a participant."""
    session = ConsultationSession.objects.filter(pk=session_id).first()
    if session is None:
        raise ResourceNotFoundError(f"Consultation session {session_id} not found.")
    if actor.id not in (session.user_id, session.provider_id):
        raise DomainPermissionError("You do not have permission to view this session.")
    return session
