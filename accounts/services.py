from django.db import transaction

from accounts.models import User
from wallet.models import Wallet


@transaction.atomic
def register_user(*, username: str, email: str, password: str, role: str) -> User:
    """Create a user and ensure their single wallet exists atomically."""
    user = User.objects.create_user(
        username=username,
        email=email,
        password=password,
        role=role,
    )
    Wallet.objects.get_or_create(user=user)
    return user
