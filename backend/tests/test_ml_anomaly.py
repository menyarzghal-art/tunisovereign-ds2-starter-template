import numpy as np
import pandas as pd
import pytest

from tunisovereign_core.ml_anomaly import (
    DETECTORS,
    MAX_TEMP_C,
    build_events,
    build_features,
    detect_all,
    metrics,
    parse_timestamps,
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


# ---------- event mapping (rules agreed with A) ----------
def events_for(df, contamination=0.04):
    return build_events(detect_all(df, contamination=contamination))


def drift_df(peak=4.6, base_shift=-1.0, seed=0, steps=72, start=40):
    """N1 warms slowly over 6 h (rise of `peak` C) while the other fridges stay normal.
    base_shift lowers N1's setpoint so the series has room to drift."""
    df = make_df(n=200, seed=seed)
    idx = df.index[df["node_code"] == "N1"]
    df.loc[idx, "value"] += base_shift
    for k in range(steps):
        df.loc[idx[start + k], "value"] += peak * k / steps
    return df


def flagged_frame(values, flagged, slope=0.2):
    """Hand-built detect_all() output for one node: we choose which readings are flagged."""
    n = len(values)
    return pd.DataFrame({
        "node_code": "N1",
        "iso_timestamp": [t.isoformat() for t in pd.date_range("2026-12-01", periods=n, freq="5min", tz="UTC")],
        "value": values, "slope_30m": slope,
        "zscore": 0.0, "pred_zscore": 0,
        "iforest_score": [0.7 if f else 0.4 for f in flagged],   # higher = more anomalous
        "pred_iforest": [1 if f else 0 for f in flagged],
    })


def test_slow_drift_gives_medium_thermal_excursion():
    """Rule: drift = THERMAL_EXCURSION + MEDIUM. 15 warming, flagged readings, all below 8.5 C."""
    values = [5.0] * 20 + [5.0 + 0.2 * k for k in range(15)] + [5.0] * 20     # peaks at 7.8 C
    flagged = [False] * 20 + [True] * 15 + [False] * 20
    events = build_events(flagged_frame(values, flagged))
    assert len(events) == 1
    assert events[0]["anomaly_type"] == "THERMAL_EXCURSION"
    assert events[0]["severity"] == "MEDIUM"
    assert events[0]["score"] == pytest.approx(-0.7)     # real IsolationForest score, negative


def test_cooling_back_to_normal_is_not_a_drift():
    values = [5.0] * 20 + [5.0] * 15 + [5.0] * 20
    flagged = [False] * 20 + [True] * 15 + [False] * 20
    assert build_events(flagged_frame(values, flagged, slope=-0.5)) == []


def test_isolated_flagged_points_are_ignored():
    values = [5.0] * 60
    flagged = [i in (10, 30, 50) for i in range(60)]
    assert build_events(flagged_frame(values, flagged)) == []


def test_zscore_only_event_uses_the_z_value_as_score():
    df = flagged_frame([5.0 + 0.2 * k for k in range(10)], [False] * 10)
    df["pred_zscore"], df["zscore"] = 1, 3.5
    events = build_events(df)
    assert events[0]["severity"] == "MEDIUM"
    assert events[0]["score_source"] == "zscore"
    assert events[0]["score"] == pytest.approx(3.5)


def test_excursion_above_limit_over_30_min_is_critical():
    df = make_df(n=200)
    mask = (df["node_code"] == "N2") & (df.index % 200 >= 80) & (df.index % 200 < 90)  # 10 readings = 45 min
    df.loc[mask, "value"] = 9.5
    events = [e for e in events_for(df) if e["node_code"] == "N2"]
    assert [e["severity"] for e in events] == ["CRITICAL"]
    assert events[0]["anomaly_type"] == "THERMAL_EXCURSION"
    assert events[0]["max_temp"] == 9.5


def test_short_excursion_is_not_critical():
    df = make_df(n=200)
    mask = (df["node_code"] == "N2") & (df.index % 200 >= 80) & (df.index % 200 < 85)  # 5 readings = 20 min
    df.loc[mask, "value"] = 9.5
    events = [e for e in events_for(df) if e["node_code"] == "N2"]
    assert all(e["severity"] != "CRITICAL" for e in events)


def test_exactly_30_min_is_not_critical():
    df = make_df(n=200)
    mask = (df["node_code"] == "N2") & (df.index % 200 >= 80) & (df.index % 200 < 87)  # 7 readings = 30 min span
    df.loc[mask, "value"] = 9.5
    events = [e for e in events_for(df) if e["node_code"] == "N2"]
    assert all(e["severity"] != "CRITICAL" for e in events)  # "more than 30 min"


def test_drift_that_crosses_the_limit_gives_medium_then_critical():
    events = events_for(drift_df())
    sev = [e["severity"] for e in sorted(events, key=lambda e: e["start"]) if e["node_code"] == "N1"]
    assert "CRITICAL" in sev and "MEDIUM" in sev
    assert sev.index("MEDIUM") < sev.index("CRITICAL")   # early warning comes first


def test_normal_data_produces_no_critical_event():
    events = events_for(make_df(), contamination=0.01)
    assert all(e["severity"] != "CRITICAL" for e in events)


def test_event_has_real_score_and_its_source():
    df = make_df(n=200)
    mask = (df["node_code"] == "N2") & (df.index % 200 >= 80) & (df.index % 200 < 90)
    df.loc[mask, "value"] = 9.5
    ev = [e for e in events_for(df) if e["node_code"] == "N2"][0]
    assert ev["score"] < 0                       # sklearn score_samples: negative = more abnormal
    assert ev["score_source"] == "iforest"


# ---------- peer Z-score ----------
def test_zscore_peer_is_zero_for_a_single_node():
    out = build_features(make_df(nodes=("ONLY",)))
    assert (out["zscore_peer"] == 0.0).all()


def test_zscore_peer_flags_a_node_that_drifts_away_from_its_peers():
    out = detect_all(drift_df())
    n1 = out[out["node_code"] == "N1"]
    others = out[out["node_code"] != "N1"]
    assert n1["pred_zscore_peer"].sum() > 10          # the drifting fridge stands out
    assert others["pred_zscore_peer"].mean() < 0.02   # the healthy fridges do not


# ---------- mixed timestamp formats (bug found by A on a clean machine) ----------
def test_parse_timestamps_accepts_mixed_formats():
    out = parse_timestamps(pd.Series(["2026-12-01T00:00:00+00:00", "2026-12-01T00:05:00.250000+00:00"]))
    assert out.iloc[1] - out.iloc[0] == pd.Timedelta(minutes=5, milliseconds=250)
    out = parse_timestamps(pd.Series(["2026-12-01T00:05:00.250000+00:00", "2026-12-01T00:00:00+00:00"]))
    assert out.iloc[0] > out.iloc[1]                  # other order: first row has microseconds


def test_build_events_works_with_mixed_timestamp_formats():
    df = make_df(n=200)
    mask = (df["node_code"] == "N2") & (df.index % 200 >= 80) & (df.index % 200 < 90)
    df.loc[mask, "value"] = 9.5
    ts = pd.to_datetime(df["iso_timestamp"], utc=True)
    # first reading of every node has no microseconds, the others do (same instants, other format)
    df["iso_timestamp"] = [t.isoformat(timespec="microseconds") if i % 200 else t.isoformat()
                           for i, t in enumerate(ts)]
    assert df["iso_timestamp"].str.contains(r"\.").any() and not df["iso_timestamp"].str.contains(r"\.").all()
    events = [e for e in build_events(detect_all(df)) if e["node_code"] == "N2"]
    assert [e["severity"] for e in events] == ["CRITICAL"]


def test_features_group_peers_by_real_time_not_by_string():
    """The same instant written in two formats must still be one timestamp for the peer comparison."""
    df = make_df(n=60)
    df.loc[df["node_code"].isin(["N1", "N2"]), "iso_timestamp"] = \
        pd.to_datetime(df.loc[df["node_code"].isin(["N1", "N2"]), "iso_timestamp"], utc=True) \
          .map(lambda t: t.isoformat(timespec="microseconds"))
    a = build_features(df)["peer_dev"].sort_index().to_numpy()
    b = build_features(make_df(n=60))["peer_dev"].sort_index().to_numpy()
    assert abs(a - b).max() < 1e-9
