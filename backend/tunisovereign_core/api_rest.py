"""
API REST (DRF + SimpleJWT) pour le Track 2 PharmaSovereign-TN.
- POST /api/auth/register/   (crée toujours un PHARMACIST)
- POST /api/auth/login/      (JWT avec role, governorate, wallet_address)
- POST /api/auth/refresh/
- /api/v1/facilities|nodes|batches|custody-transfers|telemetry|anomalies|zk-receipts/
- POST /api/v1/darja-intent/ (déclenche l'agent LangGraph de C)
- POST /api/v1/agent/approve/ (porte humaine : reprend un thread en pause)
- POST /api/v1/scan/         (scan GS1 mobile du pharmacien)
Filtres (django-filter) : ?governorate=Sfax, ?node=3, ?metric_type=TEMP, ?severity=CRITICAL,
?anomaly_type=DIVERSION, ?gtin=..., ?status=PENDING ; tri : ?ordering=-timestamp
"""
from rest_framework import serializers, viewsets, permissions, status
from rest_framework.decorators import api_view, permission_classes
from rest_framework.response import Response
from rest_framework.views import APIView
from django.utils import timezone
from skills.gs1_verifier import GS1BarcodeAndLotVerifierSkill
from rest_framework_simplejwt.serializers import TokenObtainPairSerializer
from rest_framework_simplejwt.views import TokenObtainPairView

from .models import (
    StakeholderUser, MedicalFacility, PharmacyNode, MedicineBatch, CustodyTransfer,
    TelemetryReading, AnomalyAndForecastEvent, AgentLoopExecution, OnChainZKReceipt,
)


# ===================== 1. JWT personnalisé =====================
class SovereignTokenObtainPairSerializer(TokenObtainPairSerializer):
    @classmethod
    def get_token(cls, user):
        token = super().get_token(user)
        token["role"] = user.role
        token["governorate"] = user.governorate
        token["wallet_address"] = user.wallet_address or ""
        token["preferred_dialect"] = user.preferred_dialect
        return token


class SovereignTokenObtainPairView(TokenObtainPairView):
    serializer_class = SovereignTokenObtainPairSerializer


class RegisterSerializer(serializers.ModelSerializer):
    password = serializers.CharField(write_only=True, min_length=8)

    class Meta:
        model = StakeholderUser
        fields = ["username", "password", "email", "governorate", "wallet_address"]

    def create(self, validated_data):
        # Sécurité : l'inscription publique crée TOUJOURS un PHARMACIST.
        # Les autres rôles sont créés par un admin.
        password = validated_data.pop("password")
        user = StakeholderUser(role=StakeholderUser.Role.PHARMACIST, **validated_data)
        user.set_password(password)
        user.save()
        return user


class RegisterView(APIView):
    permission_classes = [permissions.AllowAny]

    def post(self, request):
        serializer = RegisterSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        user = serializer.save()
        return Response({"id": user.id, "username": user.username, "role": user.role},
                        status=status.HTTP_201_CREATED)


# ===================== 2. Permissions par rôle =====================
def role_permission(*roles):
    class _RolePermission(permissions.BasePermission):
        def has_permission(self, request, view):
            u = request.user
            return bool(u and u.is_authenticated and u.role in roles)
    return _RolePermission


IsPharmacist = role_permission("PHARMACIST", "REGIONAL_AUDITOR", "NATIONAL_ADMIN")
IsRegionalAuditor = role_permission("REGIONAL_AUDITOR", "NATIONAL_ADMIN")
IsNationalAdmin = role_permission("NATIONAL_ADMIN")
IsAgentService = role_permission("AGENT_SERVICE", "NATIONAL_ADMIN")


class ActionPermissionsMixin:
    """Une permission pour lire (list/retrieve), une autre pour écrire."""
    read_permission = permissions.IsAuthenticated
    write_permission = IsNationalAdmin

    def get_permissions(self):
        perm = self.read_permission if self.action in ("list", "retrieve") else self.write_permission
        return [perm()]


class GovernorateScopeMixin:
    """Un PHARMACIST ne voit que les données de son gouvernorat."""
    governorate_lookup = "governorate"

    def get_queryset(self):
        qs = super().get_queryset()
        user = self.request.user
        if user.is_authenticated and user.role == "PHARMACIST":
            qs = qs.filter(**{self.governorate_lookup: user.governorate})
        gov = self.request.query_params.get("governorate")  # filtre ?governorate=Sfax
        if gov:
            qs = qs.filter(**{self.governorate_lookup: gov})
        return qs


# ===================== 3. Serializers =====================
class MedicalFacilitySerializer(serializers.ModelSerializer):
    class Meta:
        model = MedicalFacility
        fields = "__all__"


class PharmacyNodeSerializer(serializers.ModelSerializer):
    class Meta:
        model = PharmacyNode
        fields = "__all__"


class MedicineBatchSerializer(serializers.ModelSerializer):
    class Meta:
        model = MedicineBatch
        fields = "__all__"

    def validate_gtin(self, value):
        if not value.isdigit() or len(value) not in (8, 12, 13, 14):
            raise serializers.ValidationError("GTIN invalide : 8, 12, 13 ou 14 chiffres.")
        return value


class CustodyTransferSerializer(serializers.ModelSerializer):
    class Meta:
        model = CustodyTransfer
        fields = "__all__"
        read_only_fields = ["status"]

    def validate(self, data):
        batch, src, dst = data["batch"], data["from_facility"], data["to_facility"]
        if src == dst:
            raise serializers.ValidationError("Origine et destination identiques.")
        if batch.current_facility_id != src.id:
            raise serializers.ValidationError("Le lot n'est pas dans l'établissement d'origine.")
        if data["quantity"] > batch.quantity:
            raise serializers.ValidationError("Quantité supérieure au stock du lot.")
        return data


class TelemetryReadingSerializer(serializers.ModelSerializer):
    class Meta:
        model = TelemetryReading
        fields = "__all__"


class AnomalyAndForecastEventSerializer(serializers.ModelSerializer):
    class Meta:
        model = AnomalyAndForecastEvent
        fields = "__all__"


class OnChainZKReceiptSerializer(serializers.ModelSerializer):
    class Meta:
        model = OnChainZKReceipt
        exclude = ["salt_hex"]  # le sel reste en base, jamais expose


class AgentLoopExecutionSerializer(serializers.ModelSerializer):
    zk_receipt = OnChainZKReceiptSerializer(read_only=True)

    class Meta:
        model = AgentLoopExecution
        fields = "__all__"


# ===================== 4. ViewSets =====================
class MedicalFacilityViewSet(ActionPermissionsMixin, GovernorateScopeMixin, viewsets.ModelViewSet):
    queryset = MedicalFacility.objects.all().order_by("name")
    serializer_class = MedicalFacilitySerializer
    filterset_fields = ["facility_type", "governorate"]
    ordering_fields = ["name", "created_at"]


class PharmacyNodeViewSet(ActionPermissionsMixin, GovernorateScopeMixin, viewsets.ModelViewSet):
    queryset = PharmacyNode.objects.select_related("facility").order_by("node_code")
    serializer_class = PharmacyNodeSerializer
    filterset_fields = ["facility", "node_type", "is_active"]
    governorate_lookup = "facility__governorate"


class MedicineBatchViewSet(ActionPermissionsMixin, GovernorateScopeMixin, viewsets.ModelViewSet):
    queryset = MedicineBatch.objects.select_related("current_facility").order_by("lot_number")
    serializer_class = MedicineBatchSerializer
    filterset_fields = ["gtin", "lot_number", "assigned_governorate", "current_facility"]
    ordering_fields = ["expiry_date", "quantity", "lot_number"]
    governorate_lookup = "current_facility__governorate"
    write_permission = IsRegionalAuditor


class CustodyTransferViewSet(ActionPermissionsMixin, GovernorateScopeMixin, viewsets.ModelViewSet):
    queryset = CustodyTransfer.objects.select_related("batch", "from_facility", "to_facility").order_by("-timestamp")
    serializer_class = CustodyTransferSerializer
    filterset_fields = ["batch", "status", "from_facility", "to_facility"]
    ordering_fields = ["timestamp", "quantity"]
    governorate_lookup = "from_facility__governorate"
    write_permission = IsPharmacist


class TelemetryReadingViewSet(ActionPermissionsMixin, GovernorateScopeMixin, viewsets.ModelViewSet):
    queryset = TelemetryReading.objects.select_related("node").order_by("-timestamp")
    serializer_class = TelemetryReadingSerializer
    filterset_fields = ["node", "metric_type", "ingestion_protocol"]
    ordering_fields = ["timestamp", "value"]
    governorate_lookup = "node__facility__governorate"
    write_permission = IsPharmacist


class AnomalyAndForecastEventViewSet(ActionPermissionsMixin, GovernorateScopeMixin, viewsets.ModelViewSet):
    queryset = AnomalyAndForecastEvent.objects.select_related("node").order_by("-detected_at")
    serializer_class = AnomalyAndForecastEventSerializer
    filterset_fields = ["node", "severity", "anomaly_type", "batch"]
    ordering_fields = ["detected_at", "isolation_forest_score"]
    governorate_lookup = "node__facility__governorate"
    write_permission = IsAgentService


class OnChainZKReceiptViewSet(viewsets.ReadOnlyModelViewSet):
    queryset = OnChainZKReceipt.objects.select_related("agent_execution").order_by("-block_number")
    serializer_class = OnChainZKReceiptSerializer
    filterset_fields = ["network_name", "is_verified_on_chain", "tx_hash"]
    ordering_fields = ["block_number", "created_at"]
    permission_classes = [permissions.IsAuthenticated]


# ===================== 5. Webhook Darja -> agent =====================
@api_view(["POST"])
@permission_classes([IsPharmacist])
def darja_intent_webhook(request):
    """POST /api/v1/darja-intent/ : lance l'agent (bloquant, quelques secondes)."""
    import uuid

    data = request.data
    payload = data.dict() if hasattr(data, "dict") else dict(data)
    payload["thread_id"] = payload.get("thread_id") or f"darja-{uuid.uuid4().hex[:12]}"
    payload.setdefault("darja_input", "")
    payload["transcript"] = payload["darja_input"]
    payload["requested_by"] = request.user.username

    node_code = payload.get("node_code")
    node = None
    if node_code:
        node = PharmacyNode.objects.select_related("facility").filter(node_code=node_code).first()
        if node is None:
            return Response({"detail": "Noeud inconnu."}, status=status.HTTP_404_NOT_FOUND)
        if request.user.role == "PHARMACIST" and node.facility.governorate != request.user.governorate:
            return Response({"detail": "Ce noeud n'appartient pas à votre gouvernorat."},
                            status=status.HTTP_403_FORBIDDEN)
    # "verifie le lot X" : le controle GS1 se fait depuis le gouvernorat du noeud (ou de l'utilisateur)
    payload["scanned_governorate"] = node.facility.governorate if node else request.user.governorate
    payload["governorate"] = payload["scanned_governorate"]
    try:
        from agent.graph import run_agent
    except ImportError:
        return Response({"status": "FAILED", "thread_id": payload["thread_id"],
                         "errors": ["Agent introuvable (import agent.graph impossible)."]},
                        status=status.HTTP_202_ACCEPTED)
    try:
        result = run_agent(trigger_source="DARJA_TEXT", payload=payload)
    except Exception as exc:
        return Response({"status": "FAILED", "thread_id": payload["thread_id"], "errors": [str(exc)]},
                        status=status.HTTP_500_INTERNAL_SERVER_ERROR)
    return Response(result, status=status.HTTP_200_OK)


@api_view(["POST"])
@permission_classes([IsRegionalAuditor])
def approve_agent(request):
    """POST /api/v1/agent/approve/ {"thread_id": "...", "approved": true|false}"""
    thread_id = request.data.get("thread_id")
    approved = request.data.get("approved")
    if not thread_id or not isinstance(approved, bool):
        return Response({"detail": "Champs obligatoires : thread_id (texte) et approved (true ou false)."},
                        status=status.HTTP_400_BAD_REQUEST)
    try:
        from agent.graph import resume_agent
    except ImportError:
        return Response({"detail": "resume_agent introuvable."}, status=status.HTTP_503_SERVICE_UNAVAILABLE)
    try:
        result = resume_agent(thread_id, approved)
    except Exception as exc:
        return Response({"status": "FAILED", "thread_id": thread_id, "errors": [str(exc)]},
                        status=status.HTTP_500_INTERNAL_SERVER_ERROR)
    return Response(result, status=status.HTTP_200_OK)


@api_view(["GET"])
@permission_classes([IsRegionalAuditor])
def agent_executions(request):
    """GET /api/v1/agent/executions/ : dernières exécutions terminées."""
    rows = AgentLoopExecution.objects.select_related("zk_receipt").order_by("-created_at")[:30]
    out = []
    for e in rows:
        receipt = getattr(e, "zk_receipt", None)
        out.append({
            "thread_id": e.thread_id,
            "trigger_source": e.trigger_source,
            "created_at": e.created_at.isoformat(),
            "summary": (e.final_recommendation or "")[:200],
            "tx_hash": receipt.tx_hash if receipt else None,
        })
    return Response(out, status=status.HTTP_200_OK)

# ===================== 6. Scan GS1 =====================
@api_view(["POST"])
@permission_classes([IsPharmacist])
def scan_barcode(request):
    """
    POST /api/v1/scan/
    Corps : {"gtin": "...", "lot_number": "...", "node_code": "TUN-HOP-01"}
    Utilise la Skill GS1, enregistre un TelemetryReading de type SCAN, renvoie le verdict.
    """
    gtin = request.data.get("gtin")
    lot_number = request.data.get("lot_number")
    node_code = request.data.get("node_code")

    if not (gtin and lot_number and node_code):
        return Response(
            {"detail": "Champs obligatoires : gtin, lot_number, node_code."},
            status=status.HTTP_400_BAD_REQUEST,
        )

    try:
        node = PharmacyNode.objects.select_related("facility").get(node_code=node_code)
    except PharmacyNode.DoesNotExist:
        return Response({"detail": "Noeud inconnu."}, status=status.HTTP_404_NOT_FOUND)

    # Un pharmacien ne peut scanner que depuis un noeud de son gouvernorat
    user = request.user
    if user.role == "PHARMACIST" and node.facility.governorate != user.governorate:
        return Response(
            {"detail": "Ce noeud n'appartient pas à votre gouvernorat."},
            status=status.HTTP_403_FORBIDDEN,
        )

    verdict = GS1BarcodeAndLotVerifierSkill().run({
        "gtin": gtin,
        "lot_number": lot_number,
        "scanned_governorate": node.facility.governorate,
    })

    TelemetryReading.objects.create(
        node=node,
        timestamp=timezone.now(),
        metric_type=TelemetryReading.MetricType.SCAN,
        value=1.0 if verdict["valid"] else 0.0,
        scan_payload={"gtin": gtin, "lot_number": lot_number, **verdict},
        ingestion_protocol="REST",
    )
    return Response(verdict, status=status.HTTP_200_OK)