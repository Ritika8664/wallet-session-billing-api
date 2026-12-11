from rest_framework import status
from rest_framework.response import Response
from rest_framework.views import exception_handler


class DomainError(Exception):
    """Base exception for business rule and validation failures (HTTP 400)."""


class InvalidStateTransitionError(DomainError):
    """Raised when a session or transaction attempts a disallowed transition."""


class InsufficientBalanceError(DomainError):
    """Raised when a user's wallet lacks enough funds for an operation."""


class BusinessRuleError(DomainError):
    """Raised when a domain invariant or rule is violated."""


class DomainPermissionError(Exception):
    """Raised when an authenticated user is not authorized for an action (HTTP 403)."""


class ResourceNotFoundError(Exception):
    """Raised when a requested domain object does not exist (HTTP 404)."""


def custom_exception_handler(exc, context):
    """Map domain exceptions to clean JSON HTTP responses."""
    response = exception_handler(exc, context)
    if response is not None:
        return response

    if isinstance(exc, DomainError):
        return Response({"detail": str(exc)}, status=status.HTTP_400_BAD_REQUEST)
    if isinstance(exc, DomainPermissionError):
        return Response({"detail": str(exc)}, status=status.HTTP_403_FORBIDDEN)
    if isinstance(exc, ResourceNotFoundError):
        return Response({"detail": str(exc)}, status=status.HTTP_404_NOT_FOUND)

    return None
