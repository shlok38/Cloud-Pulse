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
