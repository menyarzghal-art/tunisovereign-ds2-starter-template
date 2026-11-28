"""Evaluate the cold-chain detectors on the labeled CSV from the simulator.

Usage (from the project root):
    python simulator/simulator.py --seed 42 --anomalies --out anomalies.csv
    python backend/evaluate_ml.py --csv anomalies.csv
    python backend/evaluate_ml.py --csv anomalies.csv --report docs/ML_REPORT.md

Only TEMP rows are scored: DIVERSION anomalies are SCAN rows, caught by the
GS1 skill (wrong governorate), not by the temperature detectors.
"""
import argparse
import os
import sys

import pandas as pd

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from tunisovereign_core.ml_anomaly import DETECTORS, detect_all, metrics  # noqa: E402

CONTAMINATIONS = (0.02, 0.03, 0.04, 0.05, 0.08)


def load_temp_rows(path: str) -> pd.DataFrame:
    df = pd.read_csv(path)
    df = df[df["metric_type"] == "TEMP"].copy()
    df["anomaly_type"] = df["anomaly_type"].fillna("")
    return df


def table(rows, headers):
    out = ["| " + " | ".join(headers) + " |", "|" + "|".join("---" for _ in headers) + "|"]
    out += ["| " + " | ".join(str(c) for c in r) + " |" for r in rows]
    return "\n".join(out)


def main():
    ap = argparse.ArgumentParser(description="Precision / recall / F1 of the detectors")
    ap.add_argument("--csv", required=True)
    ap.add_argument("--contamination", type=float, default=0.04)
    ap.add_argument("--window", type=int, default=24, help="rolling Z-score window (readings)")
    ap.add_argument("--z", type=float, default=3.0, help="Z-score threshold")
    ap.add_argument("--max-c", type=float, default=8.5, help="cold-chain temperature limit")
    ap.add_argument("--report", help="write the report to this Markdown file")
    args = ap.parse_args()

    df = load_temp_rows(args.csv)
    y = df["is_anomaly"].astype(int)
    res = detect_all(df, contamination=args.contamination, window=args.window,
                     z_threshold=args.z, max_c=args.max_c)
    y = res["is_anomaly"].astype(int)

    lines = [f"# Cold-chain detection report",
             "",
             f"Dataset: `{os.path.basename(args.csv)}`, {len(res)} TEMP readings, "
             f"{int(y.sum())} labeled anomalies ({100 * y.mean():.1f}%).",
             f"Parameters: threshold={args.max_c} C, Z-score window={args.window}, "
             f"|Z|>{args.z}, IsolationForest contamination={args.contamination}.",
             "",
             "## Overall metrics (anomaly class)",
             ""]
    rows = []
    for name in DETECTORS:
        m = metrics(y, res[f"pred_{name}"])
        rows.append([name, m["precision"], m["recall"], m["f1"], m["tp"], m["fp"], m["fn"], m["tn"]])
    lines.append(table(rows, ["detector", "precision", "recall", "F1", "TP", "FP", "FN", "TN"]))

    lines += ["", "## Recall by anomaly type", ""]
    rows = []
    for atype in sorted(t for t in res["anomaly_type"].unique() if t):
        sub = res[res["anomaly_type"] == atype]
        rows.append([atype, len(sub)] + [round(float(sub[f"pred_{n}"].mean()), 3) for n in DETECTORS])
    lines.append(table(rows, ["type", "points"] + list(DETECTORS)))

    lines += ["", "## IsolationForest: effect of `contamination`", ""]
    rows = []
    for c in CONTAMINATIONS:
        r = detect_all(df, contamination=c, window=args.window, z_threshold=args.z, max_c=args.max_c)
        m = metrics(r["is_anomaly"].astype(int), r["pred_iforest"])
        rows.append([c, m["precision"], m["recall"], m["f1"]])
    lines.append(table(rows, ["contamination", "precision", "recall", "F1"]))

    lines += ["", "## Reading the results", "",
              "- For vaccines a false negative (missed excursion) costs more than a false alarm, "
              "so recall matters more than precision here.",
              "- DIVERSION anomalies are SCAN rows: they are caught by the GS1 skill "
              "(WRONG_GOVERNORATE), not scored here."]
    report = "\n".join(lines)
    print(report)

    if args.report:
        os.makedirs(os.path.dirname(os.path.abspath(args.report)), exist_ok=True)
        with open(args.report, "w", encoding="utf-8") as f:
            f.write(report + "\n")
        print(f"\nreport written: {args.report}")


if __name__ == "__main__":
    main()
