"""
GraphQL (Strawberry) : facilities -> nodes -> 10 dernières anomalies,
lignée de custody d'un lot, traces d'agent + reçus ZK.
Le N+1 est évité avec des DataLoader (un par niveau de relation).
"""
from datetime import datetime
from typing import List, Optional

import strawberry
from asgiref.sync import sync_to_async
from strawberry.dataloader import DataLoader
from strawberry.django.views import AsyncGraphQLView
from strawberry.types import Info

from .models import (
    AgentLoopExecution, AnomalyAndForecastEvent, CustodyTransfer,
    MedicalFacility, MedicineBatch, PharmacyNode,
)


# =====================================================================
# 1. DataLoaders : une seule requête SQL pour TOUTES les clés demandées
# =====================================================================
async def load_nodes(facility_ids: List) -> List[List[PharmacyNode]]:
    @sync_to_async
    def fetch():
        grouped = {fid: [] for fid in facility_ids}
        for node in PharmacyNode.objects.filter(facility_id__in=facility_ids).order_by("node_code"):
            grouped[node.facility_id].append(node)
        return grouped

    grouped = await fetch()
    return [grouped[fid] for fid in facility_ids]  # même ordre que les clés !


async def load_anomalies(node_ids: List[int]) -> List[List[AnomalyAndForecastEvent]]:
    @sync_to_async
    def fetch():
        grouped = {nid: [] for nid in node_ids}
        rows = AnomalyAndForecastEvent.objects.filter(node_id__in=node_ids).order_by("-detected_at")
        for row in rows:
            if len(grouped[row.node_id]) < 10:  # 10 plus récentes par noeud
                grouped[row.node_id].append(row)
        return grouped

    grouped = await fetch()
    return [grouped[nid] for nid in node_ids]


async def load_transfers(batch_ids: List) -> List[List[CustodyTransfer]]:
    @sync_to_async
    def fetch():
        grouped = {bid: [] for bid in batch_ids}
        rows = (
            CustodyTransfer.objects.filter(batch_id__in=batch_ids)
            .select_related("from_facility", "to_facility")
            .order_by("timestamp")
        )
        for row in rows:
            grouped[row.batch_id].append(row)
        return grouped

    grouped = await fetch()
    return [grouped[bid] for bid in batch_ids]


def make_loaders() -> dict:
    """Créés PAR REQUÊTE : le cache d'un DataLoader ne doit jamais être partagé."""
    return {
        "nodes": DataLoader(load_fn=load_nodes),
        "anomalies": DataLoader(load_fn=load_anomalies),
        "transfers": DataLoader(load_fn=load_transfers),
    }


# =====================================================================
# 2. Types GraphQL
# =====================================================================
@strawberry.type
class AnomalyType:
    id: int
    anomaly_type: str
    severity: str
    isolation_forest_score: float
    forecasted_deficit_24h: float
    detected_at: datetime
    batch_id: Optional[str]


@strawberry.type
class PharmacyNodeType:
    node_code: str
    node_type: str
    is_active: bool
    node_pk: strawberry.Private[int]

    @strawberry.field
    async def latest_anomalies(self, info: Info) -> List[AnomalyType]:
        rows = await info.context["loaders"]["anomalies"].load(self.node_pk)
        return [
            AnomalyType(
                id=a.id, anomaly_type=a.anomaly_type, severity=a.severity,
                isolation_forest_score=a.isolation_forest_score,
                forecasted_deficit_24h=a.forecasted_deficit_24h,
                detected_at=a.detected_at,
                batch_id=str(a.batch_id) if a.batch_id else None,
            )
            for a in rows
        ]


@strawberry.type
class FacilityType:
    id: str
    name: str
    facility_type: str
    governorate: str
    stock_quota_limit: int
    facility_pk: strawberry.Private[object]

    @strawberry.field
    async def nodes(self, info: Info) -> List[PharmacyNodeType]:
        rows = await info.context["loaders"]["nodes"].load(self.facility_pk)
        return [
            PharmacyNodeType(
                node_code=n.node_code, node_type=n.node_type,
                is_active=n.is_active, node_pk=n.id,
            )
            for n in rows
        ]


@strawberry.type
class TransferType:
    from_facility: str
    to_facility: str
    quantity: int
    status: str
    timestamp: datetime


@strawberry.type
class BatchType:
    gtin: str
    lot_number: str
    assigned_governorate: str
    quantity: int
    current_facility: str
    expiry_date: str
    batch_pk: strawberry.Private[object]

    @strawberry.field
    async def custody_lineage(self, info: Info) -> List[TransferType]:
        rows = await info.context["loaders"]["transfers"].load(self.batch_pk)
        return [
            TransferType(
                from_facility=t.from_facility.name, to_facility=t.to_facility.name,
                quantity=t.quantity, status=t.status, timestamp=t.timestamp,
            )
            for t in rows
        ]


@strawberry.type
class ZKReceiptType:
    zk_commitment_hash: str
    tx_hash: str
    block_number: int
    network_name: str
    is_verified_on_chain: bool


@strawberry.type
class AgentExecutionType:
    thread_id: str
    trigger_source: str
    darja_transcript: str
    final_recommendation: str
    confidence_score: float
    created_at: datetime
    zk_receipt: Optional[ZKReceiptType]


# =====================================================================
# 3. Authentification + droits
# =====================================================================
def _require_user(info: Info):
    user = info.context.get("user")
    if user is None or not user.is_authenticated:
        raise PermissionError("Authentification requise (header Authorization: Bearer <token>).")
    return user


# =====================================================================
# 4. Requêtes racine
# =====================================================================
@sync_to_async
def _fetch_facilities(user, governorate):
    qs = MedicalFacility.objects.order_by("name")
    if user.role == "PHARMACIST":
        qs = qs.filter(governorate=user.governorate)
    if governorate:
        qs = qs.filter(governorate=governorate)
    return [
        FacilityType(
            id=str(f.id), name=f.name, facility_type=f.facility_type,
            governorate=f.governorate, stock_quota_limit=f.stock_quota_limit,
            facility_pk=f.id,
        )
        for f in qs
    ]


@sync_to_async
def _fetch_batch(user, gtin, lot_number):
    qs = MedicineBatch.objects.select_related("current_facility").filter(gtin=gtin, lot_number=lot_number)
    if user.role == "PHARMACIST":
        qs = qs.filter(current_facility__governorate=user.governorate)
    b = qs.first()
    if b is None:
        return None
    return BatchType(
        gtin=b.gtin, lot_number=b.lot_number, assigned_governorate=b.assigned_governorate,
        quantity=b.quantity, current_facility=b.current_facility.name,
        expiry_date=b.expiry_date.isoformat(), batch_pk=b.id,
    )


@sync_to_async
def _fetch_executions(limit):
    rows = AgentLoopExecution.objects.select_related("zk_receipt").order_by("-created_at")[:limit]
    out = []
    for e in rows:
        r = getattr(e, "zk_receipt", None)  # None si pas encore de reçu
        receipt = None
        if r is not None:
            receipt = ZKReceiptType(
                zk_commitment_hash=r.zk_commitment_hash, tx_hash=r.tx_hash,
                block_number=r.block_number, network_name=r.network_name,
                is_verified_on_chain=r.is_verified_on_chain,
            )
        out.append(AgentExecutionType(
            thread_id=e.thread_id, trigger_source=e.trigger_source,
            darja_transcript=e.darja_transcript, final_recommendation=e.final_recommendation,
            confidence_score=e.confidence_score, created_at=e.created_at, zk_receipt=receipt,
        ))
    return out


@strawberry.type
class Query:
    @strawberry.field
    async def facilities(self, info: Info, governorate: Optional[str] = None) -> List[FacilityType]:
        user = _require_user(info)
        return await _fetch_facilities(user, governorate)

    @strawberry.field
    async def batch_lineage(self, info: Info, gtin: str, lot_number: str) -> Optional[BatchType]:
        user = _require_user(info)
        return await _fetch_batch(user, gtin, lot_number)

    @strawberry.field
    async def agent_executions(self, info: Info, limit: int = 10) -> List[AgentExecutionType]:
        user = _require_user(info)
        if user.role not in ("REGIONAL_AUDITOR", "NATIONAL_ADMIN", "AGENT_SERVICE"):
            raise PermissionError("Réservé aux auditeurs, admins et à l'agent.")
        return await _fetch_executions(max(1, min(limit, 50)))


schema = strawberry.Schema(query=Query)


# =====================================================================
# 5. Vue /graphql/ : lit le JWT et crée les DataLoaders de la requête
# =====================================================================
class JWTAsyncGraphQLView(AsyncGraphQLView):
    async def get_context(self, request, response):
        from rest_framework_simplejwt.authentication import JWTAuthentication

        user = None
        try:
            result = await sync_to_async(JWTAuthentication().authenticate)(request)
            if result:
                user = result[0]
        except Exception:
            user = None
        return {"request": request, "response": response, "user": user, "loaders": make_loaders()}