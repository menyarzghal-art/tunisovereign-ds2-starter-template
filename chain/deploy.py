"""Deploie TuniSovereignLedger sur Anvil avec Web3.py (J2, membre D).

Pre-requis : `forge build` deja lance (cree out/TuniSovereignLedger.sol/TuniSovereignLedger.json).
Usage (depuis la racine du projet) :
  python chain/deploy.py               # deploie toujours un nouveau contrat
  python chain/deploy.py --if-missing  # ne deploie que si aucun contrat n'existe a CONTRACT_ADDRESS
                                       # (utilise au demarrage du conteneur backend)
Resultat : l'adresse du contrat est ecrite dans .env (CONTRACT_ADDRESS=...).
"""
import json
import os
import sys
import time
from pathlib import Path

from dotenv import dotenv_values, load_dotenv
from web3 import Web3

ROOT = Path(__file__).resolve().parent.parent
ARTIFACT = ROOT / "out" / "TuniSovereignLedger.sol" / "TuniSovereignLedger.json"
ENV_FILE = ROOT / ".env"


def load_artifact() -> tuple[list, str]:
    """Lit l'ABI et le bytecode produits par `forge build`."""
    data = json.loads(ARTIFACT.read_text(encoding="utf-8"))
    return data["abi"], data["bytecode"]["object"]


def save_address(address: str) -> None:
    """Remplace (ou ajoute) la ligne CONTRACT_ADDRESS dans .env."""
    lines = ENV_FILE.read_text(encoding="utf-8").splitlines() if ENV_FILE.exists() else []
    lines = [l for l in lines if not l.startswith("CONTRACT_ADDRESS=")]
    lines.append(f"CONTRACT_ADDRESS={address}")
    ENV_FILE.write_text("\n".join(lines) + "\n", encoding="utf-8")


def _connect(retries: int = 10) -> Web3:
    w3 = Web3(Web3.HTTPProvider(os.getenv("WEB3_RPC_URL", "http://localhost:8545")))
    for _ in range(retries):
        if w3.is_connected():
            return w3
        time.sleep(2)
    raise SystemExit("Anvil n'est pas joignable : lancez `docker compose up -d anvil`.")


def already_deployed(w3: Web3) -> str | None:
    """Adresse du contrat s'il y a deja du code a CONTRACT_ADDRESS, sinon None."""
    address = dotenv_values(ENV_FILE).get("CONTRACT_ADDRESS") or os.getenv("CONTRACT_ADDRESS")
    if not address:
        return None
    try:
        code = w3.eth.get_code(Web3.to_checksum_address(address))
    except Exception:
        return None
    return address if code and len(code) > 0 else None


def deploy(if_missing: bool = False) -> str:
    load_dotenv(ENV_FILE)
    w3 = _connect()
    if if_missing:
        existing = already_deployed(w3)
        if existing:
            print(f"Contrat deja deploye a {existing} : rien a faire.")
            return existing
    if not ARTIFACT.exists():
        raise SystemExit(f"ABI introuvable ({ARTIFACT}) : lancez d'abord `forge build`.")

    account = w3.eth.account.from_key(os.environ["AGENT_PRIVATE_KEY"])
    abi, bytecode = load_artifact()
    Ledger = w3.eth.contract(abi=abi, bytecode=bytecode)

    tx = Ledger.constructor().build_transaction({
        "from": account.address,
        "nonce": w3.eth.get_transaction_count(account.address),
        "chainId": w3.eth.chain_id,
    })
    signed = account.sign_transaction(tx)
    tx_hash = w3.eth.send_raw_transaction(signed.raw_transaction)
    receipt = w3.eth.wait_for_transaction_receipt(tx_hash)

    address = receipt.contractAddress
    save_address(address)
    print(f"Contrat deploye a l'adresse : {address}")
    print(f"tx_hash du deploiement      : {tx_hash.to_0x_hex()}")
    print(f"Bloc                        : {receipt.blockNumber}")
    print("Adresse enregistree dans .env (CONTRACT_ADDRESS)")
    return address


if __name__ == "__main__":
    deploy(if_missing="--if-missing" in sys.argv)