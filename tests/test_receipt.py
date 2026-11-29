"""Receipt arguments passed to D's record_receipt (no network, no database)."""
from agent.integrations import make_commitment
from agent.recorder import build_receipt_args
from skills.zk_custody_prover import ZKBatchCustodyProverSkill

SALT = "cd" * 32


def anchored_state() -> dict:
    return {
        "thread_id": "t-1",
        "commitment": "0x" + "ab" * 32, "zk_salt": SALT,
        "zk_public": {"units": 3000, "max_units": 9000},
        "zk_transfer": {"batch_id": "b1", "lot_number": "L1", "from_facility": "Tunis",
                        "to_facility": "Tataouine", "quantity": 3000},
        "plan": {"to_gov": "Tataouine"},
        "tx_hash": "0x" + "12" * 32,
        "chain": {"block": 7, "network": "anvil-31337", "contract": "0xabc"},
    }


def test_no_arguments_when_nothing_was_anchored():
    assert build_receipt_args({"commitment": "0x" + "ab" * 32}) is None   # no tx_hash
    assert build_receipt_args({"tx_hash": "0x" + "12" * 32}) is None      # no commitment


def test_arguments_match_the_signature_of_record_receipt():
    args = build_receipt_args(anchored_state())
    assert set(args) == {"zk", "chain", "transfer", "governorate"}
    assert args["governorate"] == "Tataouine"
    assert args["zk"]["salt"] == SALT
    assert args["zk"]["public_inputs"] == {"units": 3000, "max_units": 9000}
    assert args["chain"]["tx_hash"].startswith("0x") and args["chain"]["block"] == 7
    assert args["transfer"] == anchored_state()["zk_transfer"]
    assert "salt" not in args["transfer"]


def test_no_receipt_when_the_committed_transfer_is_incomplete():
    state = anchored_state()
    del state["zk_transfer"]["lot_number"]
    assert build_receipt_args(state) is None


def test_committed_transfer_allows_the_recomputation_check():
    state = {"plan": {"gtin": "06191234567890", "from_gov": "Tunis",
                      "to_gov": "Tataouine", "approved": 3000},
             "anomaly": {"lot_number": "LOT-1"}, "stock_info": {"stock": {"Tunis": 9000}}}
    out = make_commitment(state)
    assert out["ok"] is True
    check = ZKBatchCustodyProverSkill().run({
        "mode": "verify", **out["transfer"],
        "commitment": out["commitment"], "salt": out["salt"]})
    assert check["ok"] is True