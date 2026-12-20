"""Alert rules, kept free of database code so they are easy to test and explain.

Alert behaviour (state-based, no duplicates):
  * Each (host, metric) has a level: ok, warning (value >= warning threshold)
    or critical (value >= critical threshold).
  * At most ONE active alert exists per (host, metric).
  * Same level as the active alert  -> just update its latest value (no new alert).
  * Level changes                   -> resolve the active alert, and open a new
                                       one if the new level is warning/critical.
  * Back to ok                      -> resolve the active alert.

Flapping protection ("confirm count", ALERT_CONFIRM_COUNT, default 3):
  The level used above is not the latest reading on its own. It is the level the
  last N readings agree on:
  * raise (ok -> warning, warning -> critical) only when ALL of the last N readings
    are at least that high;
  * lower (critical -> warning, warning -> ok) only when ALL of the last N readings
    are below the current level.
  Anything in between keeps the current state. With N = 1 every reading counts on
  its own (the behaviour before this rule existed).
"""

from dataclasses import dataclass
from datetime import timedelta

LEVEL_ORDER = {"ok": 0, "unknown": 1, "warning": 2, "critical": 3}


def classify(value: float, warning: float, critical: float) -> str:
    if value >= critical:
        return "critical"
    if value >= warning:
        return "warning"
    return "ok"


@dataclass(frozen=True)
class AlertAction:
    resolve_existing: bool = False
    update_existing: bool = False
    open_new: str | None = None  # severity of the alert to open, if any


def confirmed_level(active_severity: str | None, recent_levels: list[str], confirm: int) -> str:
    """Return the level the alert should be at, given the most recent readings (newest first).

    `active_severity` is the severity of the current active alert (None means "ok").
    """
    current = active_severity or "ok"
    window = recent_levels[:max(confirm, 1)]
    if len(window) < max(confirm, 1):
        return current  # not enough readings yet to change anything
    rank = LEVEL_ORDER.__getitem__
    lowest = min(window, key=rank)
    highest = max(window, key=rank)
    if rank(lowest) > rank(current):
        return lowest  # every recent reading is above the current level -> raise
    if rank(highest) < rank(current):
        return highest  # every recent reading is below the current level -> lower
    return current


def plan_alert_action(active_severity: str | None, level: str) -> AlertAction:
    if active_severity is None:
        return AlertAction(open_new=None if level == "ok" else level)
    if level == active_severity:
        return AlertAction(update_existing=True)
    return AlertAction(resolve_existing=True, open_new=None if level == "ok" else level)


def overall_health(levels: list[str]) -> str:
    """critical > warning > unknown > healthy. No data at all -> unknown."""
    if not levels:
        return "unknown"
    worst = max(levels, key=lambda lvl: LEVEL_ORDER.get(lvl, 1))
    return "healthy" if worst == "ok" else worst


def rule_condition_met(readings: list[tuple], operator: str, threshold: float,
                       duration_minutes: int, now) -> bool:
    """Has the condition held continuously for duration_minutes up to `now`?

    readings: (collected_at, value) pairs, oldest first, ending with the newest reading.
    The condition is "value above threshold" or "value below threshold" (strictly).
    We find where the current unbroken run of matching readings started; the rule fires
    when that run is at least duration_minutes long. Duration 0 = fire on the first match.
    """
    if not readings:
        return False

    def matches(value: float) -> bool:
        return value > threshold if operator == "above" else value < threshold

    run_start = None
    for collected_at, value in reversed(readings):
        if not matches(value):
            break
        run_start = collected_at
    if run_start is None:
        return False
    return now - run_start >= timedelta(minutes=duration_minutes)
