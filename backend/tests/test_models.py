import uuid

import pytest
from pydantic import ValidationError

from app.models import MetricEvent, ThresholdUpdate, validate_threshold_for_metric


def event(**overrides):
    data = {
        "event_id": str(uuid.uuid4()),
        "host": "docker-host",
        "metric": "cpu_percent",
        "value": 12.5,
        "unit": "percent",
        "source": "prometheus",
        "collected_at": "2026-01-01T10:00:00+02:00",
    }
    data.update(overrides)
    return data


def test_valid_event_is_normalized_to_utc():
    e = MetricEvent.model_validate(event())
    assert e.collected_at.utcoffset().total_seconds() == 0
    assert e.collected_at.hour == 8


def test_naive_timestamp_treated_as_utc():
    e = MetricEvent.model_validate(event(collected_at="2026-01-01T10:00:00"))
    assert e.collected_at.hour == 10 and e.collected_at.tzinfo is not None


@pytest.mark.parametrize("overrides", [
    {"metric": "gpu_percent"},
    {"unit": "bytes_per_second"},
    {"value": -1},
    {"value": 150},
    {"value": float("nan")},
    {"source": "made-up"},
    {"host": ""},
    {"event_id": "not-a-uuid"},
    {"collected_at": "yesterday"},
])
def test_invalid_events_rejected(overrides):
    with pytest.raises(ValidationError):
        MetricEvent.model_validate(event(**overrides))


def test_network_event_allows_large_values():
    e = MetricEvent.model_validate(event(metric="network_bytes_per_sec", unit="bytes_per_second",
                                         value=5e8))
    assert e.value == 5e8


def test_threshold_update_rules():
    ThresholdUpdate(warning=10, critical=20)
    with pytest.raises(ValidationError):
        ThresholdUpdate(warning=20, critical=20)
    with pytest.raises(ValidationError):
        ThresholdUpdate(warning=-1, critical=20)


def test_percent_threshold_cannot_exceed_100():
    with pytest.raises(ValueError):
        validate_threshold_for_metric("cpu_percent", ThresholdUpdate(warning=50, critical=150))
    validate_threshold_for_metric("network_bytes_per_sec", ThresholdUpdate(warning=50, critical=150))
    with pytest.raises(ValueError):
        validate_threshold_for_metric("gpu_percent", ThresholdUpdate(warning=1, critical=2))
