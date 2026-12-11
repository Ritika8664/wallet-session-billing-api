from rest_framework.permissions import BasePermission

from accounts.models import User


class IsUserRole(BasePermission):
    """Allow access only to authenticated users with role USER."""

    message = "Only users with the USER role can perform this action."

    def has_permission(self, request, view) -> bool:
        return bool(
            request.user
            and request.user.is_authenticated
            and request.user.role == User.Role.USER
        )


class IsProviderRole(BasePermission):
    """Allow access only to authenticated users with role PROVIDER."""

    message = "Only users with the PROVIDER role can perform this action."

    def has_permission(self, request, view) -> bool:
        return bool(
            request.user
            and request.user.is_authenticated
            and request.user.role == User.Role.PROVIDER
        )
