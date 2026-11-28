"""Cold-chain anomaly detection (Track 2, PharmaSovereign-TN).

Pure pandas / scikit-learn module with no Django import, so it is easy to test
and to evaluate on the labeled CSV produced by simulator/simulator.py.

Four detectors are compared:
  - threshold : temperature above the cold-chain limit (8.5 C)
  - zscore    : rolling Z-score per node (configurable window)
  - iforest   : IsolationForest on (temperature, 30-min slope, rolling Z-score,
                deviation from peer nodes)
  - combined  : threshold OR iforest
"""
import numpy as np
import pandas as pd
from sklearn.ensemble import IsolationForest
from sklearn.metrics import confusion_matrix, precision_recall_fscore_support

MAX_TEMP_C = 8.5
DETECTORS = ("threshold", "zscore", "iforest", "combined")


def build_features(df: pd.DataFrame, steps_30m: int = 6, window: int = 24) -> pd.DataFrame:
    """Add slope_30m and zscore columns, computed per node in time order.

    df needs: node_code, iso_timestamp, value (TEMP rows only).
    - slope_30m: temperature change over the last 30 minutes (steps_30m readings).
    - zscore: (value - rolling mean) / rolling std, using only the previous
      `window` readings of the same node (no look-ahead).
    """
    df = df.sort_values(["node_code", "iso_timestamp"]).reset_index(drop=True)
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
    df["peer_dev"] = node_dev - node_dev.groupby(df["iso_timestamp"]).transform("median")
    return df


def detect_all(df: pd.DataFrame, contamination: float = 0.04, window: int = 24,
               z_threshold: float = 3.0, steps_30m: int = 6, max_c: float = MAX_TEMP_C,
               random_state: int = 42) -> pd.DataFrame:
    """Run the four detectors. Adds pred_* columns (0/1) and iforest_score."""
    df = build_features(df, steps_30m=steps_30m, window=window)

    df["pred_threshold"] = (df["value"] > max_c).astype(int)
    df["pred_zscore"] = (df["zscore"].abs() > z_threshold).astype(int)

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
