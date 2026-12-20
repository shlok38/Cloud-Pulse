from datetime import datetime, timezone

from collector import METRIC_UNITS, SimulatedSource, build_events, parse_query_result, parse_values_by_host


def vector(value):
    return {"status": "success", "data": {"resultType": "vector",
                                          "result": [{"metric": {}, "value": [1700000000, value]}]}}


def test_parse_vector_value():
    assert parse_query_result(vector("42.5")) == 42.5


def test_parse_scalar_value():
    payload = {"status": "success", "data": {"resultType": "scalar", "result": [1700000000, "7"]}}
    assert parse_query_result(payload) == 7.0


def test_parse_empty_result_is_missing():
    payload = {"status": "success", "data": {"resultType": "vector", "result": []}}
    assert parse_query_result(payload) is None


def test_parse_error_and_garbage_are_missing():
    assert parse_query_result({"status": "error", "error": "bad query"}) is None
    assert parse_query_result(vector("NaN")) is None
    assert parse_query_result(vector("not-a-number")) is None
    assert parse_query_result(None) is None


def test_build_events_normalizes_and_skips_missing():
    now = datetime(2026, 1, 1, 12, 0, tzinfo=timezone.utc)
    events = build_events(
        {"cpu_percent": 101.2, "memory_percent": -0.001, "disk_percent": None,
         "network_bytes_per_sec": 1234.5678, "unknown_metric": 5},
        host="h1", source="prometheus", now=now,
    )
    by_metric = {e["metric"]: e for e in events}
    assert set(by_metric) == {"cpu_percent", "memory_percent", "network_bytes_per_sec"}
    assert by_metric["cpu_percent"]["value"] == 100.0
    assert by_metric["memory_percent"]["value"] == 0.0
    assert by_metric["network_bytes_per_sec"]["unit"] == "bytes_per_second"
    for e in events:
        assert e["host"] == "h1"
        assert e["source"] == "prometheus"
        assert e["collected_at"] == "2026-01-01T12:00:00+00:00"
        assert e["unit"] == METRIC_UNITS[e["metric"]]
    assert len({e["event_id"] for e in events}) == len(events)


def test_simulated_values_stay_in_range():
    src = SimulatedSource(seed=1)
    for _ in range(200):
        values = src.read()
        for metric in ("cpu_percent", "memory_percent", "disk_percent"):
            assert 0 <= values[metric] <= 100
        assert values["network_bytes_per_sec"] > 0
    events = build_events(src.read(), host="h", source=src.source)
    assert all(e["source"] == "simulated" for e in events)


def test_parse_values_by_host():
    payload = {"status": "success", "data": {"resultType": "vector", "result": [
        {"metric": {"host": "docker-host"}, "value": [1700000000, "12.5"]},
        {"metric": {"host": "web-1"}, "value": [1700000000, "80"]},
        {"metric": {}, "value": [1700000000, "5"]},                      # no host label -> skipped
        {"metric": {"host": "bad"}, "value": [1700000000, "NaN"]},       # not finite -> skipped
    ]}}
    assert parse_values_by_host(payload) == {"docker-host": 12.5, "web-1": 80.0}


def test_parse_values_by_host_errors_give_empty():
    assert parse_values_by_host({"status": "error"}) == {}
    scalar = {"status": "success", "data": {"resultType": "scalar", "result": [1, "2"]}}
    assert parse_values_by_host(scalar) == {}
    assert parse_values_by_host(None) == {}


def test_simulated_source_reports_one_named_host():
    src = SimulatedSource(seed=2, host="lab-pc")
    hosts = src.read_hosts()
    assert list(hosts) == ["lab-pc"] and "cpu_percent" in hosts["lab-pc"]
