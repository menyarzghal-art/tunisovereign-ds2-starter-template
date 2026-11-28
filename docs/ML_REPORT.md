# Cold-chain detection report

Dataset: `anomalies.csv`, 1440 TEMP readings, 62 labeled anomalies (4.3%).
Parameters: threshold=8.5 C, Z-score window=24, |Z|>3.0, IsolationForest contamination=0.04.

## Overall metrics (anomaly class)

| detector | precision | recall | F1 | TP | FP | FN | TN |
|---|---|---|---|---|---|---|---|
| threshold | 1.0 | 0.371 | 0.5412 | 23 | 0 | 39 | 1378 |
| zscore | 0.0938 | 0.0484 | 0.0638 | 3 | 29 | 59 | 1349 |
| iforest | 0.6724 | 0.629 | 0.65 | 39 | 19 | 23 | 1359 |
| combined | 0.6724 | 0.629 | 0.65 | 39 | 19 | 23 | 1359 |

## Recall by anomaly type

| type | points | threshold | zscore | iforest | combined |
|---|---|---|---|---|---|
| THERMAL_DRIFT | 52 | 0.25 | 0.0 | 0.558 | 0.558 |
| THERMAL_EXCURSION | 10 | 1.0 | 0.3 | 1.0 | 1.0 |

## IsolationForest: effect of `contamination`

| contamination | precision | recall | F1 |
|---|---|---|---|
| 0.02 | 0.7586 | 0.3548 | 0.4835 |
| 0.03 | 0.7273 | 0.5161 | 0.6038 |
| 0.04 | 0.6724 | 0.629 | 0.65 |
| 0.05 | 0.6528 | 0.7581 | 0.7015 |
| 0.08 | 0.5345 | 1.0 | 0.6966 |

## Reading the results

- For vaccines a false negative (missed excursion) costs more than a false alarm, so recall matters more than precision here.
- DIVERSION anomalies are SCAN rows: they are caught by the GS1 skill (WRONG_GOVERNORATE), not scored here.
