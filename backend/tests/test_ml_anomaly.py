import numpy as np
import pandas as pd
import pytest

from tunisovereign_core.ml_anomaly import (
    DETECTORS,
    MAX_TEMP_C,
    build_features,
    detect_all,
    metrics,
)

NODES = ("N1", "N2", "N3", "N4")


def make_df(n=120, nodes=NODES, seed=0):
    """Normal fridge readings: 5 C + day/night cycle + noise, same timestamps for all nodes."""
    rng = np.random.default_rng(seed)
    times = pd.date_range("2026-12-01", periods=n, freq="5min", tz="UTC")
    rows = []
    for node in nodes:
        base = 5.0 + rng.uniform(-0.2, 0.2)
        for i, ts in enumerate(times):
            hour = ts.hour + ts.minute / 60.0
            value = base + 1.2 * np.sin(2 * np.pi * (hour - 6) / 24.0) + rng.normal(0, 0.2)
            rows.append({"node_code": node, "iso_timestamp": ts.isoformat(),
                         "value": round(float(value), 2), "is_anomaly": 0})
    return pd.DataFrame(rows)


# ---------- features ----------
def test_build_features_adds_columns():
    out = build_features(make_df())
    for col in ("slope_30m", "zscore", "peer_dev"):
        assert col in out.columns


def test_zscore_first_reading_is_zero():
    """No look-ahead: the first readings of a node have no history, so Z = 0."""
    out = build_features(make_df())
    first = out.groupby("node_code").head(1)
    assert (first["zscore"] == 0.0).all()


def test_peer_dev_is_zero_for_single_node():
    out = build_features(make_df(nodes=("ONLY",)))
    assert (out["peer_dev"].abs() < 1e-9).all()


# ---------- detectors ----------
def test_threshold_is_strict():
    df = make_df(n=40)
    df.loc[0, "value"] = MAX_TEMP_C        # exactly at the limit: not an excursion
    df.loc[1, "value"] = MAX_TEMP_C + 0.1  # above the limit
    out = detect_all(df)
    by_value = out.set_index("value")["pred_threshold"]
    assert by_value[MAX_TEMP_C] == 0
    assert by_value[MAX_TEMP_C + 0.1] == 1


def test_detect_all_adds_binary_predictions():
    out = detect_all(make_df())
    for name in DETECTORS:
        assert set(out[f"pred_{name}"].unique()) <= {0, 1}
    assert "iforest_score" in out.columns


def test_iforest_catches_thermal_excursion():
    df = make_df()
    mask = (df["node_code"] == "N2") & (df.index % 120 >= 50) & (df.index % 120 < 60)
    df.loc[mask, "value"] = 9.5
    df.loc[mask, "is_anomaly"] = 1
    out = detect_all(df, contamination=0.05)
    caught = out.loc[out["is_anomaly"] == 1, "pred_iforest"].mean()
    assert caught >= 0.8


def test_detection_is_reproducible():
    df = make_df()
    a = detect_all(df.copy())["pred_iforest"].to_numpy()
    b = detect_all(df.copy())["pred_iforest"].to_numpy()
    assert (a == b).all()


# ---------- metrics ----------
def test_metrics_perfect_prediction():
    m = metrics([0, 0, 1, 1], [0, 0, 1, 1])
    assert m["precision"] == 1.0 and m["recall"] == 1.0 and m["f1"] == 1.0
    assert (m["tp"], m["fp"], m["fn"], m["tn"]) == (2, 0, 0, 2)


def test_metrics_misses_everything():
    m = metrics([0, 1, 1, 0], [0, 0, 0, 0])
    assert m["recall"] == 0.0
    assert m["fn"] == 2


def test_metrics_false_alarms_lower_precision():
    m = metrics([0, 0, 0, 1], [1, 1, 0, 1])
    assert m["recall"] == 1.0
    assert m["precision"] == pytest.approx(1 / 3, abs=1e-3)
