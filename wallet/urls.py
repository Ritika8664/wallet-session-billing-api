from django.urls import path

from wallet.views import (
    RechargeCallbackView,
    RechargeInitiateView,
    RechargeListView,
    WalletDetailView,
)

urlpatterns = [
    path("", WalletDetailView.as_view(), name="wallet-detail"),
    path("recharge/", RechargeInitiateView.as_view(), name="wallet-recharge"),
    path("recharge/callback/", RechargeCallbackView.as_view(), name="wallet-recharge-callback"),
    path("recharges/", RechargeListView.as_view(), name="wallet-recharge-list"),
]
