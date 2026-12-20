from app.alerting import AlertAction, classify, overall_health, plan_alert_action


def test_classify_boundaries():
    assert classify(69.9, 70, 90) == "ok"
    assert classify(70, 70, 90) == "warning"      # thresholds are inclusive
    assert classify(89.99, 70, 90) == "warning"
    assert classify(90, 70, 90) == "critical"


def test_no_active_alert():
    assert plan_alert_action(None, "ok") == AlertAction()
    assert plan_alert_action(None, "warning") == AlertAction(open_new="warning")
    assert plan_alert_action(None, "critical") == AlertAction(open_new="critical")


def test_same_level_does_not_duplicate():
    assert plan_alert_action("warning", "warning") == AlertAction(update_existing=True)
    assert plan_alert_action("critical", "critical") == AlertAction(update_existing=True)


def test_level_change_resolves_and_reopens():
    assert plan_alert_action("warning", "critical") == AlertAction(resolve_existing=True, open_new="critical")
    assert plan_alert_action("critical", "warning") == AlertAction(resolve_existing=True, open_new="warning")


def test_recovery_resolves():
    assert plan_alert_action("warning", "ok") == AlertAction(resolve_existing=True)


def test_overall_health():
    assert overall_health([]) == "unknown"
    assert overall_health(["ok", "ok"]) == "healthy"
    assert overall_health(["ok", "unknown"]) == "unknown"
    assert overall_health(["ok", "warning", "unknown"]) == "warning"
    assert overall_health(["critical", "warning"]) == "critical"


# ---------- flapping protection (confirmed_level) ----------
from app.alerting import confirmed_level  # noqa: E402


def test_needs_n_high_readings_to_open():
    # newest first
    assert confirmed_level(None, ["warning", "warning"], 3) == "ok"              # not enough readings yet
    assert confirmed_level(None, ["warning", "ok", "warning"], 3) == "ok"        # not all high
    assert confirmed_level(None, ["warning", "warning", "warning"], 3) == "warning"


def test_opens_at_the_level_all_readings_reach():
    assert confirmed_level(None, ["critical", "critical", "warning"], 3) == "warning"
    assert confirmed_level(None, ["critical", "critical", "critical"], 3) == "critical"


def test_hovering_value_keeps_state():
    # Value bouncing around the warning threshold: no change in either direction.
    assert confirmed_level("warning", ["ok", "warning", "ok"], 3) == "warning"
    assert confirmed_level(None, ["warning", "ok", "warning"], 3) == "ok"


def test_needs_n_low_readings_to_close_or_lower():
    assert confirmed_level("warning", ["ok", "ok", "warning"], 3) == "warning"
    assert confirmed_level("warning", ["ok", "ok", "ok"], 3) == "ok"
    assert confirmed_level("critical", ["warning", "ok", "warning"], 3) == "warning"
    assert confirmed_level("critical", ["ok", "ok", "ok"], 3) == "ok"


def test_escalates_only_when_sustained():
    assert confirmed_level("warning", ["critical", "critical", "warning"], 3) == "warning"
    assert confirmed_level("warning", ["critical", "critical", "critical"], 3) == "critical"


def test_confirm_one_reacts_to_every_reading():
    assert confirmed_level(None, ["warning"], 1) == "warning"
    assert confirmed_level("warning", ["ok"], 1) == "ok"
    assert confirmed_level("warning", ["critical", "ok"], 1) == "critical"  # only the newest counts
