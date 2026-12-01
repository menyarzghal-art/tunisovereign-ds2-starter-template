# ColdChainThermalDriftSkill

File: `skills/coldchain_thermal_drift.py` - Owner: member B - Tests: 6 unit tests (member B)

## When to use
When a THERMAL_EXCURSION event arrives for a fridge (`node_code`) and the agent must confirm,
from the last readings, that the cold chain is really broken. The agent calls it in the
`ml_verify` node. It is not used for DIVERSION events (the GS1 skill covers those).

## Input
`run({"readings": [{"timestamp": iso8601, "value": float}, ...], "node_code": str (optional),
"max_temp_c": float (optional, default 8.5)})`
`load_recent_readings(node_code, count=48)` builds `readings` from the database
(48 readings of 5 minutes = 4 hours, oldest first). It needs Django.

## Output
{
  "ok": true,
  "status": "OK" | "WARNING" | "CRITICAL",
  "reasons": [],
  "excursion_minutes": float, "ongoing": bool,
  "max_temp": float, "last_temp": float, "slope_30m": float,
  "node_code": "str or null"
}
or `{"ok": false, "reasons": [...]}` when the input is unusable.

## Rules
- CRITICAL (EXCURSION_OVER_30_MIN): above 8.5 C for more than 30 minutes.
- WARNING (EXCURSION_UNDER_30_MIN): an excursion of 30 minutes or less.
- WARNING (RISING_NEAR_LIMIT): still under the limit but rising by 0.5 C or more in
  30 minutes while at 7.0 C or above.
- OK: otherwise (reasons is empty).
- ok = false: MISSING_READINGS, NOT_ENOUGH_READINGS (fewer than 2 readings) or INVALID_READING.

## In the agent
- Only for THERMAL_EXCURSION events that carry a node_code. Otherwise it is skipped.
- OK: no transfer is planned (the run ends with the status NO_ACTION). If the event said
  CRITICAL, the contradiction is written in the trace (4 hour window).
- WARNING or CRITICAL: the severity can only go up, never down. A CRITICAL pauses the run
  until an auditor decides.
- ok = false (or COLDCHAIN_UNAVAILABLE when the skill or the database fails): the excursion
  is "not verified". The event severity is kept and it is never treated as OK.
- The step detail is saved in the trace (`skills_trace[].detail`) and in AgentLoopExecution.