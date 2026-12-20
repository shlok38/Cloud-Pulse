"""Alert rules, kept free of database code so they are easy to test and explain.

Alert behaviour (state-based, no duplicates):
  * Each (host, metric) has a level: ok, warning (value >= warning threshold)
    or critical (value >= critical threshold).
  * At most ONE active alert exists per (host, metric).
  * Same level as the active alert  -> just update its latest value (no new alert).
  * Level changes                   -> resolve the active alert, and open a new
                                       one if the new level is warning/critical.
  * Back to ok                      -> resolve the active alert.
"""

from dataclasses import dataclass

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
