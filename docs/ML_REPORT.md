# Cold-chain detection report

> **Synthetic data.** All numbers come from simulated telemetry (`simulator/simulator.py`, seed 42 unless stated) with anomalies injected by us. They cannot be extrapolated to real hospitals or real sensors.

Dataset: `anom.csv`, 1440 TEMP readings, 62 labeled anomalies (4.3%).
Parameters: limit=8.5 C, rolling Z-score window=24, |Z|>3.0, IsolationForest contamination=0.04.

## Overall metrics (anomaly class, one dataset)

| detector | precision | recall | F1 | TP | FP | FN | TN |
|---|---|---|---|---|---|---|---|
| threshold (> limit) | 1.0 | 0.371 | 0.5412 | 23 | 0 | 39 | 1378 |
| rolling Z-score (raw value) | 0.0938 | 0.0484 | 0.0638 | 3 | 29 | 59 | 1349 |
| Z-score vs peer fridges (median/MAD) | 0.5905 | 1.0 | 0.7425 | 62 | 43 | 0 | 1335 |
| IsolationForest | 0.6724 | 0.629 | 0.65 | 39 | 19 | 23 | 1359 |
| threshold OR IsolationForest | 0.6724 | 0.629 | 0.65 | 39 | 19 | 23 | 1359 |

> **Honest note:** the robust Z-score (peer fridges) looks good partly because all simulated fridges share the same daily cycle, which makes the comparison easier than on a real network.

## Recall by anomaly type

| type | points | threshold (> limit) | rolling Z-score (raw value) | Z-score vs peer fridges (median/MAD) | IsolationForest | threshold OR IsolationForest |
|---|---|---|---|---|---|---|
| THERMAL_DRIFT | 52 | 0.25 | 0.0 | 1.0 | 0.558 | 0.558 |
| THERMAL_EXCURSION | 10 | 1.0 | 0.3 | 1.0 | 1.0 | 1.0 |

## IsolationForest: effect of `contamination`

| contamination | precision | recall | F1 |
|---|---|---|---|
| 0.02 | 0.7586 | 0.3548 | 0.4835 |
| 0.03 | 0.7273 | 0.5161 | 0.6038 |
| 0.04 | 0.6724 | 0.629 | 0.65 |
| 0.05 | 0.6528 | 0.7581 | 0.7015 |
| 0.08 | 0.5345 | 1.0 | 0.6966 |

## Robustness: mean over 20 simulator seeds (contamination 0.04)

| detector | precision | recall | F1 |
|---|---|---|---|
| threshold (> limit) | 1.00 | 0.35 | 0.49 |
| rolling Z-score (raw value) | 0.14 | 0.05 | 0.08 |
| Z-score vs peer fridges (median/MAD) | 0.58 | 0.93 | 0.71 |
| IsolationForest | 0.64 | 0.59 | 0.61 |
| threshold OR IsolationForest | 0.64 | 0.60 | 0.61 |

One seed can be lucky: use these means rather than a single run when quoting numbers.

## Known limit: slow drift that stays below the limit

Drift readings at or below 8.5 C are the hard case: the threshold cannot see them, only the IsolationForest (through the slope and the deviation from peer fridges) can. Recall on those readings over 20 seeds:

| contamination | mean recall, drift below limit | range over seeds | overall precision | overall recall |
|---|---|---|---|---|
| 0.04 | 0.36 | 0.12 - 0.56 | 0.64 | 0.59 |
| 0.08 | 0.77 | 0.52 - 0.97 | 0.45 | 0.84 |
| 0.12 | 0.88 | 0.62 - 1.00 | 0.33 | 0.91 |

**Recommendation: contamination 0.08 for vaccine fridges.** It catches most early drift (mean recall 0.77 on drift below the limit, against 0.36 at 0.04), but the price is precision 0.45: more than half of the flagged readings are false alarms, which means more MEDIUM events to review. 0.12 raises recall a little more and lowers precision further. This is a trade-off the team should accept knowingly. Once a drift stays above the limit for more than 30 minutes, the threshold rule turns it into a CRITICAL event.

## Reading the results

- For vaccines a false negative (missed excursion) costs more than a false alarm, so recall matters more than precision here.
- DIVERSION anomalies are SCAN rows: they are caught by the GS1 skill (WRONG_GOVERNORATE), not scored here.

### Why the rolling Z-score on the raw value is weak
- The daily cycle inflates the variance (the standard deviation of the raw series is 2 to 4 times larger than after removing the hourly mean), so a 3-sigma band is wide.
- The rolling window adapts to the anomaly: a slow drift drags its own mean along, so the Z-value never grows (drift recall is about 0).
- Tried during development: a longer window helps a little (best F1 about 0.20 at 96 readings); removing the hourly mean did **not** help (F1 0.05 to 0.15), because with one day of data each hourly mean contains the anomaly itself.
- What works: a robust Z-score of the deviation from the other fridges (`Z-score vs peer fridges`). **Caveat:** the simulator gives every fridge the same daily cycle, which makes this comparison unrealistically easy. On a real network, with different doors and rooms, expect a lower score.

### threshold OR IsolationForest
- The union keeps the recall of both detectors. On this dataset 0 reading(s) are flagged by the threshold but not by the IsolationForest, so the union gives the same numbers as the IsolationForest alone: its precision is limited by the IsolationForest's false alarms, not lifted to the threshold's 1.00.
- The story for the oral: the rule catches the known case (above 8.5 C, no false alarm), the ML catches what the rule cannot see (a drift before it crosses the limit).

