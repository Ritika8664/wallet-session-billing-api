from rest_framework import status
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from accounts.models import User
from accounts.permissions import IsProviderRole, IsUserRole
from consultations.models import ConsultationSession
from consultations.serializers import (
    AssignProviderSerializer,
    ConsultationSessionSerializer,
    CreateSessionSerializer,
    EndSessionSerializer,
    StartSessionSerializer,
)
from consultations.services import (
    accept_session,
    assign_provider,
    bill_session,
    create_session,
    end_session_by_provider,
    end_session_by_user,
    get_session_for_participant,
    start_session,
)


class SessionListCreateView(APIView):
    """List participant sessions or create a new unassigned session (USER only)."""

    def get_permissions(self):
        if self.request.method == "POST":
            return [IsUserRole()]
        return [IsAuthenticated()]

    def get(self, request):
        if request.user.role == User.Role.PROVIDER:
            sessions = ConsultationSession.objects.filter(provider=request.user)
        else:
            sessions = ConsultationSession.objects.filter(user=request.user)
        return Response(
            ConsultationSessionSerializer(sessions, many=True).data,
            status=status.HTTP_200_OK,
        )

    def post(self, request):
        serializer = CreateSessionSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)

        session = create_session(
            user=request.user,
            per_minute_cost=serializer.validated_data.get("per_minute_cost"),
        )
        return Response(
            ConsultationSessionSerializer(session).data,
            status=status.HTTP_201_CREATED,
        )


class SessionDetailView(APIView):
    """Retrieve details of a single consultation session for participants."""

    permission_classes = [IsAuthenticated]

    def get(self, request, session_id: int):
        session = get_session_for_participant(session_id=session_id, actor=request.user)
        return Response(
            ConsultationSessionSerializer(session).data,
            status=status.HTTP_200_OK,
        )


class AssignProviderView(APIView):
    """Assign a PROVIDER to an unassigned session (USER only)."""

    permission_classes = [IsUserRole]

    def post(self, request, session_id: int):
        serializer = AssignProviderSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)

        session = assign_provider(
            session_id=session_id,
            actor=request.user,
            provider_id=serializer.validated_data["provider_id"],
        )
        return Response(
            ConsultationSessionSerializer(session).data,
            status=status.HTTP_200_OK,
        )


class AcceptSessionView(APIView):
    """Accept an assigned session (PROVIDER only)."""

    permission_classes = [IsProviderRole]

    def post(self, request, session_id: int):
        session = accept_session(session_id=session_id, actor=request.user)
        return Response(
            ConsultationSessionSerializer(session).data,
            status=status.HTTP_200_OK,
        )


class StartSessionView(APIView):
    """Start an accepted session if wallet has >= 5x per_minute_cost (USER only)."""

    permission_classes = [IsUserRole]

    def post(self, request, session_id: int):
        serializer = StartSessionSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)

        session = start_session(
            session_id=session_id,
            actor=request.user,
            per_minute_cost=serializer.validated_data.get("per_minute_cost"),
        )
        return Response(
            ConsultationSessionSerializer(session).data,
            status=status.HTTP_200_OK,
        )


class UserEndSessionView(APIView):
    """End an in-progress session as the session owner (USER only)."""

    permission_classes = [IsUserRole]

    def post(self, request, session_id: int):
        serializer = EndSessionSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)

        session = end_session_by_user(
            session_id=session_id,
            actor=request.user,
            reason=serializer.validated_data.get("reason"),
        )
        return Response(
            ConsultationSessionSerializer(session).data,
            status=status.HTTP_200_OK,
        )


class ProviderEndSessionView(APIView):
    """End an in-progress session as the assigned provider (PROVIDER only)."""

    permission_classes = [IsProviderRole]

    def post(self, request, session_id: int):
        serializer = EndSessionSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)

        session = end_session_by_provider(
            session_id=session_id,
            actor=request.user,
            reason=serializer.validated_data.get("reason"),
        )
        return Response(
            ConsultationSessionSerializer(session).data,
            status=status.HTTP_200_OK,
        )


class BillSessionView(APIView):
    """Trigger synchronous per-minute billing for an in-progress session."""

    permission_classes = [IsAuthenticated]

    def post(self, request, session_id: int):
        result = bill_session(session_id=session_id, actor=request.user)
        return Response(
            {
                "session": ConsultationSessionSerializer(result["session"]).data,
                "newly_billed_minutes": result["newly_billed_minutes"],
                "amount_charged_now": str(result["amount_charged_now"]),
                "auto_ended": result["auto_ended"],
                "wallet_balance": str(result["wallet_balance"]),
            },
            status=status.HTTP_200_OK,
        )
