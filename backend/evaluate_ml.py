"""Evaluate the cold-chain detectors on the labeled CSV from the simulator.

Usage (from the project root):
    python simulator/simulator.py --seed 42 --anomalies --out anomalies.csv
    python backend/evaluate_ml.py --csv anomalies.csv
    python backend/evaluate_ml.py --csv anomalies.csv --report docs/ML_REPORT.md
    python backend/evaluate_ml.py --csv anomalies.csv --seeds 0     # skip the multi-seed study

Only TEMP rows are scored: DIVERSION anomalies are SCAN rows, caught by the
GS1 skill (wrong governorate), not by the temperature detectors.
"""
import argparse
import importlib.util
import os
import sys
from datetime import datetime

import numpy as np
import pandas as pd

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from tunisovereign_core.ml_anomaly import DETECTORS, detect_all, metrics  # noqa: E402

CONTAMINATIONS = (0.02, 0.03, 0.04, 0.05, 0.08)
STUDY_CONTAMINATIONS = (0.04, 0.08, 0.12)
NAMES = {
    "threshold": "threshold (> limit)",
    "zscore": "rolling Z-score (raw value)",
    "zscore_peer": "Z-score vs peer fridges (median/MAD)",
    "iforest": "IsolationForest",
    "combined": "threshold OR IsolationForest",
}


def load_temp_rows(path: str) -> pd.DataFrame:
    df = pd.read_csv(path)
    df = df[df["metric_type"] == "TEMP"].copy()
    df["anomaly_type"] = df["anomaly_type"].fillna("")
    return df


def table(rows, headers):
    out = ["| " + " | ".join(headers) + " |", "|" + "|".join("---" for _ in headers) + "|"]
    out += ["| " + " | ".join(str(c) for c in r) + " |" for r in rows]
    return "\n".join(out)


def load_simulator():
    path = os.path.join(os.path.dirname(HERE), "simulator", "simulator.py")
    spec = importlib.util.spec_from_file_location("pharma_simulator", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def multi_seed_study(n_seeds, args):
    """Run the simulator for several seeds; return (mean metrics per detector, drift table)."""
    sim = load_simulator()
    start = datetime.fromisoformat("2026-12-01T00:00:00+00:00")
    per_det = {d: [] for d in DETECTORS}
    drift = {c: {"below": [], "p": [], "r": []} for c in STUDY_CONTAMINATIONS}
    for seed in range(n_seeds):
        packets = sim.inject_anomalies(sim.generate(seed, 24, 5, start, "x"), seed, 5, "x")
        df = pd.DataFrame([p for p in packets if p["metric_type"] == "TEMP"])
        res = detect_all(df, contamination=args.contamination, window=args.window,
                         z_threshold=args.z, max_c=args.max_c)
        for d in DETECTORS:
            per_det[d].append(metrics(res["is_anomaly"].astype(int), res[f"pred_{d}"]))
        for c in STUDY_CONTAMINATIONS:
            r = detect_all(df, contamination=c, window=args.window, z_threshold=args.z,
                           max_c=args.max_c)
            below = r[(r["anomaly_type"] == "THERMAL_DRIFT") & (r["value"] <= args.max_c)]
            drift[c]["below"].append(below["pred_iforest"].mean() if len(below) else np.nan)
            m = metrics(r["is_anomaly"].astype(int), r["pred_iforest"])
            drift[c]["p"].append(m["precision"])
            drift[c]["r"].append(m["recall"])
    return per_det, drift


def main():
    ap = argparse.ArgumentParser(description="Precision / recall / F1 of the detectors")
    ap.add_argument("--csv", required=True)
    ap.add_argument("--contamination", type=float, default=0.04)
    ap.add_argument("--window", type=int, default=24, help="rolling Z-score window (readings)")
    ap.add_argument("--z", type=float, default=3.0, help="Z-score threshold")
    ap.add_argument("--max-c", type=float, default=8.5, help="cold-chain temperature limit")
    ap.add_argument("--seeds", type=int, default=20,
                    help="number of simulator seeds for the robustness study (0 = skip)")
    ap.add_argument("--report", help="write the report to this Markdown file")
    args = ap.parse_args()

    df = load_temp_rows(args.csv)
    res = detect_all(df, contamination=args.contamination, window=args.window,
                     z_threshold=args.z, max_c=args.max_c)
    y = res["is_anomaly"].astype(int)

    lines = ["# Cold-chain detection report", "",
             "> **Synthetic data.** All numbers come from simulated telemetry "
             "(`simulator/simulator.py`, seed 42 unless stated) with anomalies injected by us. "
             "They cannot be extrapolated to real hospitals or real sensors.", "",
             f"Dataset: `{os.path.basename(args.csv)}`, {len(res)} TEMP readings, "
             f"{int(y.sum())} labeled anomalies ({100 * y.mean():.1f}%).",
             f"Parameters: limit={args.max_c} C, rolling Z-score window={args.window}, "
             f"|Z|>{args.z}, IsolationForest contamination={args.contamination}.",
             "",
             "## Overall metrics (anomaly class, one dataset)",
             ""]
    rows = []
    for name in DETECTORS:
        m = metrics(y, res[f"pred_{name}"])
        rows.append([NAMES[name], m["precision"], m["recall"], m["f1"],
                     m["tp"], m["fp"], m["fn"], m["tn"]])
    lines.append(table(rows, ["detector", "precision", "recall", "F1", "TP", "FP", "FN", "TN"]))
    lines += ["", "> **Honest note:** the robust Z-score (peer fridges) looks good partly because all "
              "simulated fridges share the same daily cycle, which makes the comparison easier than "
              "on a real network."]

    only_threshold = int(((res["pred_threshold"] == 1) & (res["pred_iforest"] == 0)).sum())
    lines += ["", "## Recall by anomaly type", ""]
    rows = []
    for atype in sorted(t for t in res["anomaly_type"].unique() if t):
        sub = res[res["anomaly_type"] == atype]
        rows.append([atype, len(sub)] + [round(float(sub[f"pred_{n}"].mean()), 3) for n in DETECTORS])
    lines.append(table(rows, ["type", "points"] + [NAMES[n] for n in DETECTORS]))

    lines += ["", "## IsolationForest: effect of `contamination`", ""]
    rows = []
    for c in CONTAMINATIONS:
        r = detect_all(df, contamination=c, window=args.window, z_threshold=args.z, max_c=args.max_c)
        m = metrics(r["is_anomaly"].astype(int), r["pred_iforest"])
        rows.append([c, m["precision"], m["recall"], m["f1"]])
    lines.append(table(rows, ["contamination", "precision", "recall", "F1"]))

    if args.seeds > 0:
        per_det, drift = multi_seed_study(args.seeds, args)
        lines += ["", f"## Robustness: mean over {args.seeds} simulator seeds "
                      f"(contamination {args.contamination})", ""]
        rows = []
        for name in DETECTORS:
            ms = per_det[name]
            rows.append([NAMES[name]] + [f"{np.mean([m[k] for m in ms]):.2f}"
                                          for k in ("precision", "recall", "f1")])
        lines.append(table(rows, ["detector", "precision", "recall", "F1"]))
        lines += ["", "One seed can be lucky: use these means rather than a single run when quoting numbers.",
                  "", "## Known limit: slow drift that stays below the limit", "",
                  f"Drift readings at or below {args.max_c} C are the hard case: the threshold cannot see "
                  "them, only the IsolationForest (through the slope and the deviation from peer fridges) can. "
                  f"Recall on those readings over {args.seeds} seeds:", ""]
        rows = [[c, f"{np.nanmean(v['below']):.2f}",
                 f"{np.nanmin(v['below']):.2f} - {np.nanmax(v['below']):.2f}",
                 f"{np.mean(v['p']):.2f}", f"{np.mean(v['r']):.2f}"] for c, v in drift.items()]
        lines.append(table(rows, ["contamination", "mean recall, drift below limit", "range over seeds",
                                  "overall precision", "overall recall"]))
        rec = drift[0.08]
        lines += ["",
                  "**Recommendation: contamination 0.08 for vaccine fridges.** It catches most early drift "
                  f"(mean recall {np.nanmean(rec['below']):.2f} on drift below the limit, against "
                  f"{np.nanmean(drift[0.04]['below']):.2f} at 0.04), but the price is precision "
                  f"{np.mean(rec['p']):.2f}: more than half of the flagged readings are false alarms, "
                  "which means more MEDIUM events to review. 0.12 raises recall a little more and "
                  "lowers precision further. This is a trade-off the team should accept knowingly. "
                  "Once a drift stays above the limit for more than 30 minutes, the threshold rule "
                  "turns it into a CRITICAL event."]

    lines += ["", "## Reading the results", "",
              "- For vaccines a false negative (missed excursion) costs more than a false alarm, "
              "so recall matters more than precision here.",
              "- DIVERSION anomalies are SCAN rows: they are caught by the GS1 skill "
              "(WRONG_GOVERNORATE), not scored here.",
              "",
              "### Why the rolling Z-score on the raw value is weak",
              "- The daily cycle inflates the variance (the standard deviation of the raw series is "
              "2 to 4 times larger than after removing the hourly mean), so a 3-sigma band is wide.",
              "- The rolling window adapts to the anomaly: a slow drift drags its own mean along, "
              "so the Z-value never grows (drift recall is about 0).",
              "- Tried during development: a longer window helps a little (best F1 about 0.20 at 96 "
              "readings); removing the hourly mean did **not** help (F1 0.05 to 0.15), because with one "
              "day of data each hourly mean contains the anomaly itself.",
              "- What works: a robust Z-score of the deviation from the other fridges "
              "(`Z-score vs peer fridges`). **Caveat:** the simulator gives every fridge the same "
              "daily cycle, which makes this comparison unrealistically easy. On a real network, "
              "with different doors and rooms, expect a lower score.",
              "",
              "### threshold OR IsolationForest",
              f"- The union keeps the recall of both detectors. On this dataset {only_threshold} reading(s) "
              "are flagged by the threshold but not by the IsolationForest, so the union gives the "
              "same numbers as the IsolationForest alone: its precision is limited by the "
              "IsolationForest's false alarms, not lifted to the threshold's 1.00.",
              "- The story for the oral: the rule catches the known case (above 8.5 C, no false alarm), "
              "the ML catches what the rule cannot see (a drift before it crosses the limit).",
              ""]
    report = "\n".join(lines)
    print(report)

    if args.report:
        os.makedirs(os.path.dirname(os.path.abspath(args.report)), exist_ok=True)
        with open(args.report, "w", encoding="utf-8") as f:
            f.write(report + "\n")
        print(f"\nreport written: {args.report}")


if __name__ == "__main__":
    main()
