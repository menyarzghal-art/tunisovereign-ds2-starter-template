"""Cold-chain anomaly detection (Track 2, PharmaSovereign-TN).

Pure pandas / scikit-learn module with no Django import, so it is easy to test
and to evaluate on the labeled CSV produced by simulator/simulator.py.

Five detectors are compared:
  - threshold   : temperature above the cold-chain limit (8.5 C)
  - zscore      : rolling Z-score of the raw value per node (configurable window).
                  Weak here: the daily cycle inflates the variance and the rolling
                  window adapts to the anomaly, so a slow drift drags its own mean along.
  - zscore_peer : robust Z-score (median / MAD) of the deviation from the other fridges
                  at the same timestamp. The shared daily cycle cancels out.
  - iforest   : IsolationForest on (temperature, 30-min slope, rolling Z-score,
                deviation from peer nodes)
  - combined  : threshold OR iforest
"""
import os

import numpy as np
import pandas as pd
from sklearn.ensemble import IsolationForest
from sklearn.metrics import confusion_matrix, precision_recall_fscore_support

# Parametres modifiables dans .env (oral : "changez le seuil 8.5 C / la fenetre Z-score")
MAX_TEMP_C = float(os.getenv("COLD_CHAIN_MAX_C", "8.5"))
ZSCORE_WINDOW = int(os.getenv("ZSCORE_WINDOW", "24"))
DETECTORS = ("threshold", "zscore", "zscore_peer", "iforest", "combined")


def parse_timestamps(values) -> pd.Series:
    """ISO 8601 strings -> UTC datetimes. Accepts a mix of formats (with and without
    microseconds): without format="ISO8601" pandas guesses the format from the first
    row and fails on the others (depends on the pandas version)."""
    return pd.to_datetime(values, utc=True, format="ISO8601")


def build_features(df: pd.DataFrame, steps_30m: int = 6, window: int = ZSCORE_WINDOW) -> pd.DataFrame:
    """Add slope_30m and zscore columns, computed per node in time order.

    df needs: node_code, iso_timestamp, value (TEMP rows only).
    - slope_30m: temperature change over the last 30 minutes (steps_30m readings).
    - zscore: (value - rolling mean) / rolling std, using only the previous
      `window` readings of the same node (no look-ahead).
    """
    df = df.copy()
    df["_t"] = parse_timestamps(df["iso_timestamp"])   # real time: strings may differ in format
    df = df.sort_values(["node_code", "_t"]).reset_index(drop=True)
    grouped = df.groupby("node_code")["value"]
    df["slope_30m"] = grouped.diff(steps_30m).fillna(0.0)
    min_periods = max(2, window // 2)
    mean = grouped.transform(lambda s: s.shift(1).rolling(window, min_periods=min_periods).mean())
    std = grouped.transform(lambda s: s.shift(1).rolling(window, min_periods=min_periods).std())
    df["zscore"] = ((df["value"] - mean) / std.replace(0, np.nan)).fillna(0.0)

    # peer_dev: how far a fridge is from the other fridges at the same timestamp,
    # after removing each node's own median. The day/night cycle is shared by all
    # nodes, so it cancels out and a slow drift stands out. With a single node
    # this feature is 0.
    node_dev = df["value"] - df.groupby("node_code")["value"].transform("median")
    df["peer_dev"] = node_dev - node_dev.groupby(df["_t"]).transform("median")

    # zscore_peer: robust Z-score (median / MAD) of peer_dev over the whole batch.
    # NOTE: it relies on the fridges sharing a daily cycle (true in the simulator,
    # only approximately true in a real network), and it is fitted on the batch.
    centre = df["peer_dev"].median()
    sigma = 1.4826 * (df["peer_dev"] - centre).abs().median()
    df["zscore_peer"] = (df["peer_dev"] - centre) / sigma if sigma > 0 else 0.0
    return df.drop(columns="_t")


def detect_all(df: pd.DataFrame, contamination: float = 0.04, window: int = ZSCORE_WINDOW,
               z_threshold: float = 3.0, steps_30m: int = 6, max_c: float = MAX_TEMP_C,
               random_state: int = 42) -> pd.DataFrame:
    """Run the four detectors. Adds pred_* columns (0/1) and iforest_score."""
    df = build_features(df, steps_30m=steps_30m, window=window)

    df["pred_threshold"] = (df["value"] > max_c).astype(int)
    df["pred_zscore"] = (df["zscore"].abs() > z_threshold).astype(int)
    df["pred_zscore_peer"] = (df["zscore_peer"].abs() > z_threshold).astype(int)

    features = df[["value", "slope_30m", "zscore", "peer_dev"]].to_numpy()
    model = IsolationForest(n_estimators=150, contamination=contamination,
                            random_state=random_state)
    df["pred_iforest"] = (model.fit_predict(features) == -1).astype(int)
    df["iforest_score"] = -model.score_samples(features)  # higher = more anomalous

    df["pred_combined"] = ((df["pred_threshold"] == 1) | (df["pred_iforest"] == 1)).astype(int)
    return df


def metrics(y_true, y_pred) -> dict:
    """Precision, recall, F1 and confusion counts for the anomaly class (1)."""
    p, r, f1, _ = precision_recall_fscore_support(
        y_true, y_pred, average="binary", zero_division=0)
    tn, fp, fn, tp = confusion_matrix(y_true, y_pred, labels=[0, 1]).ravel()
    return {"precision": round(float(p), 4), "recall": round(float(r), 4),
            "f1": round(float(f1), 4),
            "tp": int(tp), "fp": int(fp), "fn": int(fn), "tn": int(tn)}


# ---------------------------------------------------------------------------
# Mapping detections -> events (rules agreed with A, owner of the Django models)
#
#   drift = THERMAL_EXCURSION + MEDIUM
#   Slow drift or other ML-flagged run  -> THERMAL_EXCURSION, severity MEDIUM
#   > 8.5 C for more than 30 minutes    -> THERMAL_EXCURSION, severity CRITICAL
#   Wrong-governorate scan              -> DIVERSION, CRITICAL (see detection_service.py)
#   Predicted stock-out                 -> STOCKOUT_FORECAST (not produced here)
#
# isolation_forest_score: for IsolationForest events it is the real sklearn
# score_samples value (negative = more abnormal). For Z-score-only events it is
# the Z value instead; the event dict says which one in "score_source".
# ---------------------------------------------------------------------------
CRITICAL_MIN_MINUTES = float(os.getenv("EXCURSION_MIN_MINUTES", "30"))
MIN_FLAGGED_POINTS = 3   # a MEDIUM event needs a persistent run, not one isolated point
MAX_GAP_STEPS = 3        # flagged points this close (in readings) belong to the same run


def _runs(indices, max_gap):
    """Group sorted integer positions into runs; positions <= max_gap apart are merged."""
    runs = []
    for i in indices:
        if runs and i - runs[-1][-1] <= max_gap:
            runs[-1].append(i)
        else:
            runs.append([i])
    return runs


def build_events(res: pd.DataFrame, max_c: float = MAX_TEMP_C,
                 min_critical_minutes: float = CRITICAL_MIN_MINUTES,
                 min_points: int = MIN_FLAGGED_POINTS, max_gap: int = MAX_GAP_STEPS) -> list:
    """Turn the output of detect_all() into a short list of events (one per episode)."""
    events = []
    res = res.copy()
    res["_ts"] = parse_timestamps(res["iso_timestamp"])
    for node, g in res.sort_values(["node_code", "_ts"]).groupby("node_code"):
        g = g.reset_index(drop=True)
        values = g["value"].to_numpy()
        if_score = -g["iforest_score"].to_numpy()          # back to sklearn score_samples
        flagged = ((g["pred_iforest"] == 1) | (g["pred_zscore"] == 1)).to_numpy()

        # 1) CRITICAL: consecutive readings above max_c lasting more than 30 min
        critical_runs = []
        for run in _runs([i for i in range(len(g)) if values[i] > max_c], 1):
            minutes = (g["_ts"][run[-1]] - g["_ts"][run[0]]).total_seconds() / 60.0
            if minutes > min_critical_minutes:
                critical_runs.append((run[0], run[-1]))
                events.append({
                    "node_code": node, "anomaly_type": "THERMAL_EXCURSION",
                    "severity": "CRITICAL", "score": float(if_score[run[0]:run[-1] + 1].min()),
                    "score_source": "iforest", "start": g["_ts"][run[0]], "end": g["_ts"][run[-1]],
                    "points": len(run), "max_temp": float(values[run[0]:run[-1] + 1].max()),
                })

        # 2) MEDIUM: persistent ML-flagged runs. Readings inside a CRITICAL episode (and its
        #    short recovery tail) belong to that event, but the flagged readings BEFORE it
        #    stay as a MEDIUM early warning (this is what a slow drift looks like).
        covered = set()
        for c, d in critical_runs:
            covered.update(range(c, d + max_gap + 1))
        for run in _runs([i for i in range(len(g)) if flagged[i] and i not in covered], max_gap):
            if len(run) < min_points:
                continue
            if g.loc[run, "slope_30m"].mean() <= 0:   # cooling back to normal is not a drift
                continue
            used_if = bool(g.loc[run, "pred_iforest"].any())
            if used_if:
                score, source = float(if_score[run].min()), "iforest"
            else:
                z = g.loc[run, "zscore"]
                score, source = float(z.loc[z.abs().idxmax()]), "zscore"
            events.append({
                "node_code": node, "anomaly_type": "THERMAL_EXCURSION", "severity": "MEDIUM",
                "score": score, "score_source": source, "start": g["_ts"][run[0]],
                "end": g["_ts"][run[-1]], "points": len(run),
                "max_temp": float(values[run].max()),
            })
    return events
