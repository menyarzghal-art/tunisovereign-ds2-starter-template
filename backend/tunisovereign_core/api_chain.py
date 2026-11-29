"""Routes blockchain 

- POST /api/v1/custody-transfers/<id>/anchor/  : ancre un transfert on-chain (auditeur)
- GET  /api/v1/zk-receipts/<id>/verify/        : relit le contrat et verifie le recu (auditeur)
"""
from datetime import date

from django.shortcuts import get_object_or_404
from rest_framework import status
from rest_framework.decorators import api_view, permission_classes
from rest_framework.response import Response

from chain.client import AnchorRejected

from .api_rest import IsRegionalAuditor
from .chain_integration import CommitmentRefused, anchor_and_record, verify_receipt
from .models import AgentLoopExecution, CustodyTransfer, OnChainZKReceipt


@api_view(["POST"])
@permission_classes([IsRegionalAuditor])
def anchor_transfer(request, pk: int):
    """Ancre un transfert : quantite transferee <= quantite du manifeste PCT (le lot)."""
    transfer = get_object_or_404(
        CustodyTransfer.objects.select_related("batch", "from_facility", "to_facility"), pk=pk)
    if transfer.status != CustodyTransfer.Status.PENDING:
        return Response({"detail": f"Transfert deja {transfer.status}."}, status=status.HTTP_409_CONFLICT)

    execution = AgentLoopExecution.objects.create(
        thread_id=f"transfer-{transfer.pk}-{date.today():%Y%m%d}",
        trigger_source="REST_ANCHOR",
        skills_executed=["zk_batch_custody_prover"],
    )
    try:
        receipt = anchor_and_record(
            execution,
            batch_id=transfer.batch_id, lot_number=transfer.batch.lot_number,
            from_facility=transfer.from_facility.name, to_facility=transfer.to_facility.name,
            quantity=transfer.quantity, manifest_quantity=transfer.batch.quantity,
            governorate=transfer.to_facility.governorate,
        )
    except (CommitmentRefused, AnchorRejected) as exc:
        transfer.status = CustodyTransfer.Status.REJECTED
        transfer.save(update_fields=["status"])
        execution.final_recommendation = f"Refuse : {exc}"
        execution.save(update_fields=["final_recommendation"])
        return Response({"detail": "Ancrage refuse.", "reason": str(exc)}, status=status.HTTP_409_CONFLICT)
    except ConnectionError as exc:
        execution.delete()
        return Response({"detail": str(exc)}, status=status.HTTP_503_SERVICE_UNAVAILABLE)

    transfer.status = CustodyTransfer.Status.COMPLETED
    transfer.save(update_fields=["status"])
    execution.final_recommendation = f"Transfert ancre on-chain (tx {receipt.tx_hash})"
    execution.confidence_score = 1.0
    execution.save(update_fields=["final_recommendation", "confidence_score"])
    return Response({
        "receipt_id": receipt.id, "tx_hash": receipt.tx_hash, "block_number": receipt.block_number,
        "zk_commitment_hash": receipt.zk_commitment_hash, "verified": receipt.is_verified_on_chain,
    }, status=status.HTTP_201_CREATED)


@api_view(["GET"])
@permission_classes([IsRegionalAuditor])
def verify_zk_receipt(request, pk: int):
    receipt = get_object_or_404(OnChainZKReceipt, pk=pk)
    try:
        return Response(verify_receipt(receipt))
    except ConnectionError as exc:
        return Response({"detail": str(exc)}, status=status.HTTP_503_SERVICE_UNAVAILABLE)
    