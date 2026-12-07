"""Client Web3.py du contrat TuniSovereignLedger (J2, membre D).

Fonctions utilisees par le reste du projet (contrat d'interface, docs/CONTRACTS.md) :
  anchor_commitment(commitment, governorate, thread_id, units, max_units) -> dict
  get_settlement(commitment) -> dict | None

Track 2 : units = quantite transferee, max_units = quantite du manifeste PCT.
Le contrat refuse (revert) si units > max_units ou si le commitment est deja ancre.
"""
import json
import os
from pathlib import Path

from dotenv import dotenv_values, load_dotenv
from web3 import Web3
from web3.exceptions import ContractLogicError

ROOT = Path(__file__).resolve().parent.parent
ARTIFACT = ROOT / "out" / "TuniSovereignLedger.sol" / "TuniSovereignLedger.json"
load_dotenv(ROOT / ".env")


class AnchorRejected(Exception):
    """Le contrat a refuse l'ancrage (quota depasse ou double ancrage)."""


def _w3() -> Web3:
    w3 = Web3(Web3.HTTPProvider(os.getenv("WEB3_RPC_URL", "http://localhost:8545")))
    if not w3.is_connected():
        raise ConnectionError("Blockchain injoignable (WEB3_RPC_URL). Anvil est-il lance ?")
    return w3


def contract_address() -> str:
    """Adresse du contrat : celle que deploy.py a ecrite dans .env (relue a chaque appel, donc
    un redeploiement est pris en compte sans redemarrer Django), sinon la variable d'environnement."""
    address = dotenv_values(ROOT / ".env").get("CONTRACT_ADDRESS") or os.environ.get("CONTRACT_ADDRESS")
    if not address:
        raise KeyError("CONTRACT_ADDRESS absent : lancez python chain/deploy.py")
    return Web3.to_checksum_address(address)


def _contract(w3: Web3):
    if not ARTIFACT.exists():
        raise FileNotFoundError(f"ABI introuvable ({ARTIFACT}) : lancez `forge build`.")
    abi = json.loads(ARTIFACT.read_text(encoding="utf-8"))["abi"]
    return w3.eth.contract(address=contract_address(), abi=abi)


def _to_bytes32(commitment: str) -> bytes:
    """'0x' + 64 caracteres hexadecimaux (SHA-256) -> 32 octets."""
    raw = bytes.fromhex(commitment.removeprefix("0x"))
    if len(raw) != 32:
        raise ValueError("Le commitment doit faire 32 octets (SHA-256 en hexadecimal).")
    return raw


def anchor_commitment(commitment: str, governorate: str, thread_id: str,
                      units: int, max_units: int) -> dict:
    """Ancre un commitment on-chain et renvoie le vrai tx_hash et le bloc."""
    w3 = _w3()
    ledger = _contract(w3)
    account = w3.eth.account.from_key(os.environ["AGENT_PRIVATE_KEY"])
    fn = ledger.functions.anchorZKSettlement(
        _to_bytes32(commitment), governorate, thread_id, int(units), int(max_units)
    )
    try:
        fn.call({"from": account.address})  # simulation : recupere le message du revert
        tx = fn.build_transaction({
            "from": account.address,
            "nonce": w3.eth.get_transaction_count(account.address),
            "chainId": w3.eth.chain_id,
        })
    except ContractLogicError as exc:
        raise AnchorRejected(getattr(exc, "message", None) or str(exc)) from exc

    signed = account.sign_transaction(tx)
    tx_hash = w3.eth.send_raw_transaction(signed.raw_transaction)
    receipt = w3.eth.wait_for_transaction_receipt(tx_hash)
    if receipt.status != 1:
        raise AnchorRejected("Transaction annulee par le contrat.")
    return {
        "tx_hash": tx_hash.to_0x_hex(),
        "block": receipt.blockNumber,
        "network": f"anvil-{w3.eth.chain_id}",
        "contract": ledger.address,
    }


def get_settlement(commitment: str) -> dict | None:
    """Relit un ancrage depuis la blockchain (None s'il n'existe pas)."""
    ledger = _contract(_w3())
    h, gov, thread, units, max_u, ts, agent = ledger.functions.settlements(_to_bytes32(commitment)).call()
    if ts == 0:
        return None
    return {"commitment": "0x" + h.hex(), "governorate": gov, "thread_id": thread,
            "units": units, "max_units": max_u, "timestamp": ts, "agent": agent}


if __name__ == "__main__":
    # Demo : python chain/client.py
    import hashlib, secrets
    demo = "0x" + hashlib.sha256(secrets.token_bytes(32)).hexdigest()
    print("1) Ancrage valide (300 <= 500) :")
    print("  ", anchor_commitment(demo, "Sfax", "demo-thread-001", 300, 500))
    print("2) Relecture on-chain :")
    print("  ", get_settlement(demo))
    print("3) Depassement (600 > 500) :")
    try:
        other = "0x" + hashlib.sha256(secrets.token_bytes(32)).hexdigest()
        anchor_commitment(other, "Tataouine", "demo-thread-002", 600, 500)
    except AnchorRejected as e:
        print("   REFUSE par le contrat :", e)
    print("4) Double ancrage :")
    try:
        anchor_commitment(demo, "Sfax", "demo-thread-001", 300, 500)
    except AnchorRejected as e:
        print("   REFUSE par le contrat :", e)