import base64
import json
import os
import time
import uuid
from datetime import datetime, timezone
from decimal import Decimal
from typing import Any

import boto3
from boto3.dynamodb.conditions import Key

PAYHOPPA_SERVICES = [
    "webhook-engine",
    "fraud-engine",
    "ledger-settlement",
    "reconciliation",
    "event-bus",
    "saga-refund",
    "ratelimiter",
]

VALID_INCIDENT_TRANSITIONS = {"ACKNOWLEDGED", "RESOLVED"}

_dynamodb = None
_sns = None


def get_dynamodb():
    global _dynamodb
    if _dynamodb is None:
        _dynamodb = boto3.resource("dynamodb")
    return _dynamodb


def get_sns():
    global _sns
    if _sns is None:
        _sns = boto3.client("sns")
    return _sns


def _json_default(obj: Any) -> Any:
    if isinstance(obj, Decimal):
        if obj % 1 == 0:
            return int(obj)
        return float(obj)
    raise TypeError(f"Object of type {type(obj).__name__} is not JSON serializable")


def _response(status_code: int, body: Any = None) -> dict[str, Any]:
    """Build an HTTP response without CORS headers (handled by Function URL Cors)."""
    if body is None:
        return {"statusCode": status_code, "body": ""}
    return {
        "statusCode": status_code,
        "headers": {"Content-Type": "application/json"},
        "body": json.dumps(body, default=_json_default),
    }


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def evaluate_slo(latency_ms: float, error_rate: float) -> tuple[str, str]:
    """Evaluate PayHoppa SLO thresholds and return (severity, reason)."""
    reasons = []
    if error_rate >= 5.0:
        reasons.append(f"error_rate {error_rate}% >= 5.0%")
    if latency_ms >= 1500:
        reasons.append(f"latency_ms {latency_ms}ms >= 1500ms")
    if reasons:
        return "CRITICAL", "; ".join(reasons)

    if error_rate >= 2.0:
        reasons.append(f"error_rate {error_rate}% >= 2.0%")
    if latency_ms >= 800:
        reasons.append(f"latency_ms {latency_ms}ms >= 800ms")
    if reasons:
        return "WARNING", "; ".join(reasons)

    return "HEALTHY", "Within SLO thresholds"


def emit_emf_log(
    service: str,
    metric: str,
    latency_ms: float,
    error_rate: float,
    severity: str,
) -> None:
    """Emit AWS CloudWatch Embedded Metric Format (EMF) structured JSON log."""
    emf_payload = {
        "_aws": {
            "Timestamp": int(time.time() * 1000),
            "CloudWatchMetrics": [
                {
                    "Namespace": "PayHoppa/Observability",
                    "Dimensions": [["Service"]],
                    "Metrics": [
                        {"Name": "LatencyMs", "Unit": "Milliseconds"},
                        {"Name": "ErrorRate", "Unit": "Percent"},
                    ],
                }
            ],
        },
        "Service": service,
        "service": service,
        "metric": metric,
        "latency_ms": latency_ms,
        "error_rate": error_rate,
        "LatencyMs": latency_ms,
        "ErrorRate": error_rate,
        "severity": severity,
    }
    print(json.dumps(emf_payload))


def _parse_body(event: dict[str, Any]) -> dict[str, Any]:
    raw_body = event.get("body") or "{}"
    if event.get("isBase64Encoded"):
        raw_body = base64.b64decode(raw_body).decode("utf-8")
    if isinstance(raw_body, dict):
        return raw_body
    return json.loads(raw_body)


def handle_post_telemetry(event: dict[str, Any]) -> dict[str, Any]:
    try:
        payload = _parse_body(event)
    except (ValueError, TypeError):
        return _response(400, {"error": "Invalid JSON payload"})

    service = str(payload.get("service", "")).strip()
    if not service:
        return _response(400, {"error": "Field 'service' is required"})

    try:
        latency_ms = float(payload["latency_ms"])
        error_rate = float(payload["error_rate"])
        requests_count = int(payload.get("requests_count", 100))
    except (KeyError, ValueError, TypeError):
        return _response(
            400,
            {"error": "Fields 'latency_ms' and 'error_rate' must be valid numbers"},
        )

    if latency_ms < 0 or error_rate < 0 or requests_count < 0:
        return _response(400, {"error": "Metric values cannot be negative"})

    reported_status = str(payload.get("status", "")).strip().upper()
    severity, reason = evaluate_slo(latency_ms, error_rate)
    timestamp = _now_iso()

    db = get_dynamodb()
    metrics_table = db.Table(os.environ["METRICS_TABLE"])
    metric_item = {
        "service": service,
        "timestamp": timestamp,
        "latency_ms": Decimal(str(latency_ms)),
        "error_rate": Decimal(str(error_rate)),
        "requests_count": requests_count,
        "reported_status": reported_status or severity,
        "severity": severity,
    }
    metrics_table.put_item(Item=metric_item)

    emit_emf_log(
        service=service,
        metric="telemetry_ingested",
        latency_ms=latency_ms,
        error_rate=error_rate,
        severity=severity,
    )

    incident = None
    if severity in ("WARNING", "CRITICAL"):
        incident_id = f"inc-{uuid.uuid4().hex[:10]}"
        incident = {
            "incident_id": incident_id,
            "service": service,
            "severity": severity,
            "status": "OPEN",
            "latency_ms": Decimal(str(latency_ms)),
            "error_rate": Decimal(str(error_rate)),
            "reason": reason,
            "note": "",
            "created_at": timestamp,
            "updated_at": timestamp,
        }
        incidents_table = db.Table(os.environ["INCIDENTS_TABLE"])
        incidents_table.put_item(Item=incident)

        topic_arn = os.environ.get("ALERTS_TOPIC_ARN", "")
        if topic_arn:
            sns = get_sns()
            sns.publish(
                TopicArn=topic_arn,
                Subject=f"[PayHoppa {severity}] {service} SLO Breach",
                Message=json.dumps(
                    {
                        "incident_id": incident_id,
                        "service": service,
                        "severity": severity,
                        "latency_ms": latency_ms,
                        "error_rate": error_rate,
                        "reason": reason,
                        "timestamp": timestamp,
                    }
                ),
            )

    return _response(
        201,
        {
            "message": "Telemetry recorded",
            "severity": severity,
            "telemetry": metric_item,
            "incident": incident,
        },
    )


def handle_get_overview() -> dict[str, Any]:
    db = get_dynamodb()
    metrics_table = db.Table(os.environ["METRICS_TABLE"])
    incidents_table = db.Table(os.environ["INCIDENTS_TABLE"])

    services_summary = []
    healthy_count = 0
    warning_count = 0
    critical_count = 0
    latencies = []

    for svc in PAYHOPPA_SERVICES:
        res = metrics_table.query(
            KeyConditionExpression=Key("service").eq(svc),
            ScanIndexForward=False,
            Limit=1,
        )
        items = res.get("Items", [])
        if items:
            latest = items[0]
            status = latest.get("severity", "HEALTHY")
            latency = float(latest.get("latency_ms", 0))
            error_rate = float(latest.get("error_rate", 0))
            requests_count = int(latest.get("requests_count", 0))
            last_seen = latest.get("timestamp")
            has_data = True
            latencies.append(latency)
        else:
            status = "HEALTHY"
            latency = 0.0
            error_rate = 0.0
            requests_count = 0
            last_seen = None
            has_data = False

        if status == "CRITICAL":
            critical_count += 1
        elif status == "WARNING":
            warning_count += 1
        else:
            healthy_count += 1

        services_summary.append(
            {
                "service": svc,
                "status": status,
                "latency_ms": latency,
                "error_rate": error_rate,
                "requests_count": requests_count,
                "last_seen": last_seen,
                "has_data": has_data,
            }
        )

    incidents_res = incidents_table.scan()
    all_incidents = incidents_res.get("Items", [])
    open_incidents = sum(1 for inc in all_incidents if inc.get("status") == "OPEN")

    avg_latency = round(sum(latencies) / len(latencies), 2) if latencies else 0.0

    return _response(
        200,
        {
            "summary": {
                "total_services": len(PAYHOPPA_SERVICES),
                "healthy_count": healthy_count,
                "warning_count": warning_count,
                "critical_count": critical_count,
                "open_incidents": open_incidents,
                "avg_latency_ms": avg_latency,
            },
            "services": services_summary,
        },
    )


def handle_get_incidents() -> dict[str, Any]:
    db = get_dynamodb()
    incidents_table = db.Table(os.environ["INCIDENTS_TABLE"])
    res = incidents_table.scan()
    items = res.get("Items", [])
    items.sort(key=lambda x: x.get("created_at", ""), reverse=True)
    return _response(200, {"incidents": items, "count": len(items)})


def handle_update_incident_status(
    incident_id: str, event: dict[str, Any]
) -> dict[str, Any]:
    try:
        payload = _parse_body(event)
    except (ValueError, TypeError):
        return _response(400, {"error": "Invalid JSON payload"})

    new_status = str(payload.get("status", "")).strip().upper()
    if new_status not in VALID_INCIDENT_TRANSITIONS:
        return _response(
            400,
            {"error": "Status must be ACKNOWLEDGED or RESOLVED"},
        )

    note = str(payload.get("note", "")).strip()
    db = get_dynamodb()
    incidents_table = db.Table(os.environ["INCIDENTS_TABLE"])

    existing = incidents_table.get_item(Key={"incident_id": incident_id}).get("Item")
    if not existing:
        return _response(404, {"error": f"Incident '{incident_id}' not found"})

    updated_at = _now_iso()
    update_res = incidents_table.update_item(
        Key={"incident_id": incident_id},
        UpdateExpression="SET #st = :st, #nt = :nt, updated_at = :ua",
        ExpressionAttributeNames={"#st": "status", "#nt": "note"},
        ExpressionAttributeValues={
            ":st": new_status,
            ":nt": note,
            ":ua": updated_at,
        },
        ReturnValues="ALL_NEW",
    )
    return _response(
        200,
        {
            "message": f"Incident updated to {new_status}",
            "incident": update_res.get("Attributes"),
        },
    )


def lambda_handler(event: dict[str, Any], context: Any) -> dict[str, Any]:
    http_ctx = event.get("requestContext", {}).get("http", {})
    method = (http_ctx.get("method") or event.get("httpMethod") or "GET").upper()
    raw_path = event.get("rawPath") or event.get("path") or "/"
    path = raw_path.rstrip("/") or "/"

    if method == "OPTIONS":
        return _response(200)

    if method == "POST" and path == "/telemetry":
        return handle_post_telemetry(event)

    if method == "GET" and path == "/overview":
        return handle_get_overview()

    if method == "GET" and path == "/incidents":
        return handle_get_incidents()

    if method == "POST" and path.startswith("/incidents/") and path.endswith("/status"):
        parts = [p for p in path.split("/") if p]
        if len(parts) == 3 and parts[0] == "incidents" and parts[2] == "status":
            return handle_update_incident_status(parts[1], event)

    return _response(404, {"error": f"Route not found: {method} {path}"})
