"""Integration blockchain <-> Django 

anchor_and_record(...) : Skill ZK (commitment sale) -> ancrage on-chain -> OnChainZKReceipt -> verification.
verify_receipt(receipt) : relit le contrat et recalcule le commitment avec le sel garde en base.

Utilise par :
  - l'agent de C (noeud Web3_Execute) : anchor_and_record(execution, ...)
  - POST /api/v1/custody-transfers/<id>/anchor/  (auditeur)
  - GET  /api/v1/zk-receipts/<id>/verify/        (auditeur)
"""
from chain.client import AnchorRejected, anchor_commitment, get_settlement
from skills.zk_custody_prover import ZKBatchCustodyProverSkill

from .models import AgentLoopExecution, OnChainZKReceipt


class CommitmentRefused(Exception):
    """La Skill ZK a refuse le transfert (ex. QUOTA_BREACH) avant tout envoi on-chain."""

    def __init__(self, reasons):
        super().__init__(", ".join(reasons))
        self.reasons = reasons


def anchor_and_record(execution: AgentLoopExecution, *, batch_id: str, lot_number: str,
                      from_facility: str, to_facility: str, quantity: int,
                      manifest_quantity: int, governorate: str) -> OnChainZKReceipt:
    """Cree le commitment, l'ancre on-chain, enregistre puis verifie le recu.

    Leve CommitmentRefused (refus local), AnchorRejected (revert du contrat)
    ou ConnectionError (blockchain injoignable).
    """
    transfer = {
        "batch_id": str(batch_id), "lot_number": lot_number,
        "from_facility": from_facility, "to_facility": to_facility, "quantity": int(quantity),
    }
    zk = ZKBatchCustodyProverSkill().run({"mode": "commit", **transfer,
                                          "manifest_quantity": int(manifest_quantity)})
    if not zk["ok"]:
        raise CommitmentRefused(zk["reasons"])

    units = zk["public_inputs"]["units"]
    max_units = zk["public_inputs"]["max_units"]
    chain = anchor_commitment(zk["commitment"], governorate, execution.thread_id, units, max_units)

    receipt = OnChainZKReceipt.objects.create(
        agent_execution=execution,
        zk_commitment_hash=zk["commitment"],
        salt_hex=zk["salt"],
        public_inputs_json={
            "units": units, "max_units": max_units, "governorate": governorate,
            "thread_id": execution.thread_id, "contract": chain["contract"],
            "transfer": transfer,  # detail du transfert : en base seulement, jamais on-chain
        },
        tx_hash=chain["tx_hash"],
        block_number=chain["block"],
        network_name=chain["network"],
    )
    verify_receipt(receipt)
    return receipt


def verify_receipt(receipt: OnChainZKReceipt) -> dict:
    """Compare le recu en base avec le contrat, recalcule le commitment, met a jour is_verified_on_chain."""
    pub = receipt.public_inputs_json or {}
    on_chain = get_settlement(receipt.zk_commitment_hash)

    checks = {"found_on_chain": on_chain is not None}
    if on_chain:
        checks["units_match"] = on_chain["units"] == pub.get("units")
        checks["max_units_match"] = on_chain["max_units"] == pub.get("max_units")
        checks["governorate_match"] = on_chain["governorate"] == pub.get("governorate")

    transfer = pub.get("transfer")
    if transfer and receipt.salt_hex:
        recompute = ZKBatchCustodyProverSkill().run({
            "mode": "verify", **transfer,
            "commitment": receipt.zk_commitment_hash, "salt": receipt.salt_hex,
        })
        checks["commitment_recomputed"] = recompute["ok"]

    verified = all(checks.values())
    if receipt.is_verified_on_chain != verified:
        receipt.is_verified_on_chain = verified
        receipt.save(update_fields=["is_verified_on_chain"])
    return {"receipt_id": receipt.id, "tx_hash": receipt.tx_hash, "verified": verified,
            "checks": checks, "on_chain": on_chain}


__all__ = ["anchor_and_record", "verify_receipt", "CommitmentRefused", "AnchorRejected"]