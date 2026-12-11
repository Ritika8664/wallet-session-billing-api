from django.db import IntegrityError, transaction

from accounts.models import User
from config.exceptions import BusinessRuleError
from wallet.models import Wallet


@transaction.atomic
def register_user(*, username: str, email: str, password: str, role: str) -> User:
    """Create a user and ensure their single wallet exists atomically."""
    try:
        user = User.objects.create_user(
            username=username,
            email=email,
            password=password,
            role=role,
        )
    except IntegrityError as exc:
        raise BusinessRuleError("A user with this username or email already exists.") from exc

    Wallet.objects.get_or_create(user=user)
    return user
