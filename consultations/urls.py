from django.urls import path

from consultations.views import (
    AcceptSessionView,
    AssignProviderView,
    BillSessionView,
    ProviderEndSessionView,
    SessionDetailView,
    SessionListCreateView,
    StartSessionView,
    UserEndSessionView,
)

urlpatterns = [
    path("", SessionListCreateView.as_view(), name="session-list-create"),
    path("<int:session_id>/", SessionDetailView.as_view(), name="session-detail"),
    path("<int:session_id>/assign-provider/", AssignProviderView.as_view(), name="session-assign-provider"),
    path("<int:session_id>/accept/", AcceptSessionView.as_view(), name="session-accept"),
    path("<int:session_id>/start/", StartSessionView.as_view(), name="session-start"),
    path("<int:session_id>/end/", UserEndSessionView.as_view(), name="session-user-end"),
    path("<int:session_id>/provider-end/", ProviderEndSessionView.as_view(), name="session-provider-end"),
    path("<int:session_id>/bill/", BillSessionView.as_view(), name="session-bill"),
]
