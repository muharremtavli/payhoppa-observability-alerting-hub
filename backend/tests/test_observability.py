import json
import os
import sys
from pathlib import Path
from unittest.mock import MagicMock

import pytest

SRC_DIR = Path(__file__).resolve().parents[1] / "src"
sys.path.insert(0, str(SRC_DIR))

import handler  # noqa: E402


class FakeTable:
    def __init__(self, key_name: str, sort_key: str | None = None):
        self.key_name = key_name
        self.sort_key = sort_key
        self.items: list[dict] = []

    def put_item(self, Item: dict) -> dict:
        self.items.append(dict(Item))
        return {"ResponseMetadata": {"HTTPStatusCode": 200}}

    def query(self, KeyConditionExpression=None, ScanIndexForward=True, Limit=None):
        # Extract the equality value from boto3 Key condition
        service_val = KeyConditionExpression._values[1]
        matched = [i for i in self.items if i.get(self.key_name) == service_val]
        if self.sort_key:
            matched.sort(
                key=lambda x: x.get(self.sort_key, ""),
                reverse=not ScanIndexForward,
            )
        if Limit is not None:
            matched = matched[:Limit]
        return {"Items": matched}

    def scan(self):
        return {"Items": list(self.items)}

    def get_item(self, Key: dict):
        key_val = Key[self.key_name]
        for item in self.items:
            if item.get(self.key_name) == key_val:
                return {"Item": dict(item)}
        return {}

    def update_item(
        self,
        Key: dict,
        UpdateExpression: str,
        ExpressionAttributeNames: dict,
        ExpressionAttributeValues: dict,
        ReturnValues: str = "ALL_NEW",
    ):
        key_val = Key[self.key_name]
        for item in self.items:
            if item.get(self.key_name) == key_val:
                item["status"] = ExpressionAttributeValues[":st"]
                item["note"] = ExpressionAttributeValues[":nt"]
                item["updated_at"] = ExpressionAttributeValues[":ua"]
                return {"Attributes": dict(item)}
        return {}


class FakeDynamoDB:
    def __init__(self):
        self.tables = {
            "test-metrics": FakeTable("service", "timestamp"),
            "test-incidents": FakeTable("incident_id"),
        }

    def Table(self, name: str) -> FakeTable:
        return self.tables[name]


@pytest.fixture(autouse=True)
def mock_aws_env(monkeypatch):
    monkeypatch.setenv("METRICS_TABLE", "test-metrics")
    monkeypatch.setenv("INCIDENTS_TABLE", "test-incidents")
    monkeypatch.setenv(
        "ALERTS_TOPIC_ARN",
        "arn:aws:sns:eu-central-1:123456789012:payhoppa-alerts",
    )
    fake_db = FakeDynamoDB()
    fake_sns = MagicMock()
    monkeypatch.setattr(handler, "get_dynamodb", lambda: fake_db)
    monkeypatch.setattr(handler, "get_sns", lambda: fake_sns)
    return fake_db, fake_sns


def _make_event(method: str, path: str, body: dict | None = None) -> dict:
    return {
        "requestContext": {"http": {"method": method}},
        "rawPath": path,
        "body": json.dumps(body) if body is not None else None,
    }


def test_healthy_telemetry_no_incident_and_emits_emf(mock_aws_env, capsys):
    fake_db, fake_sns = mock_aws_env
    event = _make_event(
        "POST",
        "/telemetry",
        {
            "service": "webhook-engine",
            "latency_ms": 120,
            "error_rate": 0.2,
            "requests_count": 500,
            "status": "HEALTHY",
        },
    )
    res = handler.lambda_handler(event, None)
    assert res["statusCode"] == 201
    body = json.loads(res["body"])
    assert body["severity"] == "HEALTHY"
    assert body["incident"] is None
    assert len(fake_db.tables["test-metrics"].items) == 1
    assert len(fake_db.tables["test-incidents"].items) == 0
    fake_sns.publish.assert_not_called()

    captured = capsys.readouterr().out.strip()
    emf = json.loads(captured)
    assert emf["service"] == "webhook-engine"
    assert emf["metric"] == "telemetry_ingested"
    assert emf["latency_ms"] == 120.0
    assert emf["error_rate"] == 0.2
    assert emf["severity"] == "HEALTHY"
    assert "_aws" in emf


def test_warning_threshold_triggers_incident_and_sns(mock_aws_env):
    fake_db, fake_sns = mock_aws_env
    event = _make_event(
        "POST",
        "/telemetry",
        {
            "service": "fraud-engine",
            "latency_ms": 950,
            "error_rate": 2.5,
            "requests_count": 320,
        },
    )
    res = handler.lambda_handler(event, None)
    assert res["statusCode"] == 201
    body = json.loads(res["body"])
    assert body["severity"] == "WARNING"
    assert body["incident"]["status"] == "OPEN"
    assert body["incident"]["service"] == "fraud-engine"
    assert len(fake_db.tables["test-incidents"].items) == 1
    fake_sns.publish.assert_called_once()
    assert "[PayHoppa WARNING]" in fake_sns.publish.call_args.kwargs["Subject"]


def test_critical_threshold_triggers_incident_and_sns(mock_aws_env):
    fake_db, fake_sns = mock_aws_env
    event = _make_event(
        "POST",
        "/telemetry",
        {
            "service": "ledger-settlement",
            "latency_ms": 2200,
            "error_rate": 12.0,
            "requests_count": 180,
        },
    )
    res = handler.lambda_handler(event, None)
    assert res["statusCode"] == 201
    body = json.loads(res["body"])
    assert body["severity"] == "CRITICAL"
    assert body["incident"]["status"] == "OPEN"
    assert len(fake_db.tables["test-incidents"].items) == 1
    fake_sns.publish.assert_called_once()
    publish_kwargs = fake_sns.publish.call_args.kwargs
    assert "[PayHoppa CRITICAL]" in publish_kwargs["Subject"]
    msg = json.loads(publish_kwargs["Message"])
    assert msg["service"] == "ledger-settlement"
    assert msg["severity"] == "CRITICAL"


def test_overview_and_incident_status_transitions(mock_aws_env):
    # Send one healthy and one critical telemetry
    handler.lambda_handler(
        _make_event(
            "POST",
            "/telemetry",
            {"service": "event-bus", "latency_ms": 100, "error_rate": 0.1},
        ),
        None,
    )
    crit_res = handler.lambda_handler(
        _make_event(
            "POST",
            "/telemetry",
            {"service": "saga-refund", "latency_ms": 1800, "error_rate": 6.5},
        ),
        None,
    )
    incident_id = json.loads(crit_res["body"])["incident"]["incident_id"]

    overview_res = handler.lambda_handler(_make_event("GET", "/overview"), None)
    assert overview_res["statusCode"] == 200
    overview = json.loads(overview_res["body"])
    assert overview["summary"]["total_services"] == 7
    assert overview["summary"]["critical_count"] == 1
    assert overview["summary"]["open_incidents"] == 1
    assert overview["summary"]["avg_latency_ms"] == 950.0

    # Acknowledge incident
    ack_res = handler.lambda_handler(
        _make_event(
            "POST",
            f"/incidents/{incident_id}/status",
            {"status": "ACKNOWLEDGED", "note": "On-call engineer investigating"},
        ),
        None,
    )
    assert ack_res["statusCode"] == 200
    assert json.loads(ack_res["body"])["incident"]["status"] == "ACKNOWLEDGED"

    # Resolve incident
    res_res = handler.lambda_handler(
        _make_event(
            "POST",
            f"/incidents/{incident_id}/status",
            {"status": "RESOLVED", "note": "DB connection pool scaled up"},
        ),
        None,
    )
    assert res_res["statusCode"] == 200
    resolved_inc = json.loads(res_res["body"])["incident"]
    assert resolved_inc["status"] == "RESOLVED"
    assert resolved_inc["note"] == "DB connection pool scaled up"

    # List incidents
    list_res = handler.lambda_handler(_make_event("GET", "/incidents"), None)
    assert list_res["statusCode"] == 200
    listed = json.loads(list_res["body"])
    assert listed["count"] == 1
    assert listed["incidents"][0]["status"] == "RESOLVED"


def test_options_returns_200_without_cors_headers():
    res = handler.lambda_handler(_make_event("OPTIONS", "/telemetry"), None)
    assert res["statusCode"] == 200
    headers = res.get("headers", {})
    for header_name in headers:
        assert not header_name.lower().startswith("access-control-allow-")
