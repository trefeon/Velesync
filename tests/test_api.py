"""API and MQTT ingestion tests for Velesync backend."""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient


@pytest.fixture()
def client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    db_file = tmp_path / "test_velesync.db"
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{db_file.as_posix()}")
    monkeypatch.setenv("VELESYNC_DISABLE_MQTT", "true")

    backend_dir = str(Path(__file__).resolve().parent.parent / "backend")
    if backend_dir not in sys.path:
        sys.path.insert(0, backend_dir)

    if "main" in sys.modules:
        del sys.modules["main"]

    import main

    with TestClient(main.app) as test_client:
        yield test_client, main


def test_health_and_empty_stats(client):
    test_client, _ = client
    health = test_client.get("/health")
    assert health.status_code == 200
    body = health.json()
    assert body["status"] == "ok"
    assert body["mqtt_connected"] is False
    assert body["readings_count"] == 0

    stats = test_client.get("/api/stats")
    assert stats.status_code == 200
    assert stats.json()["total_readings"] == 0
    assert stats.json()["active_devices"] == 0


def test_telemetry_ingest_history_and_devices(client):
    test_client, _ = client
    payload = {
        "device_id": "velesync-node-01",
        "temperature": 27.4,
        "humidity": 58.2,
        "light": 410.0,
    }
    res = test_client.post("/api/telemetry", json=payload)
    assert res.status_code == 201
    assert res.json()["status"] == "persisted"
    assert res.json()["data"]["device_id"] == "velesync-node-01"

    history = test_client.get("/api/history?limit=10&device_id=velesync-node-01")
    assert history.status_code == 200
    rows = history.json()
    assert len(rows) == 1
    assert rows[0]["temperature"] == 27.4
    assert rows[0]["timestamp"].endswith(("Z", "+00:00"))

    devices = test_client.get("/api/devices")
    assert devices.status_code == 200
    dev_rows = devices.json()
    assert len(dev_rows) == 1
    assert dev_rows[0]["device_id"] == "velesync-node-01"
    assert dev_rows[0]["readings"] == 1


def test_telemetry_rejects_invalid_bounds(client):
    test_client, _ = client
    bad = test_client.post(
        "/api/telemetry",
        json={"device_id": "bad/device", "temperature": 999.0, "humidity": 120.0, "light": -5},
    )
    assert bad.status_code == 422


def test_mqtt_payload_ingestion_and_malformed_drop(client):
    test_client, main = client
    saved = main.ingest_mqtt_payload(
        "sensors/esp32-lab-02/data",
        json.dumps({"temperature": 25.1, "humidity": 52.0, "light": 320.0}).encode("utf-8"),
    )
    assert saved is not None
    assert saved.device_id == "esp32-lab-02"

    dropped = main.ingest_mqtt_payload("sensors/esp32-lab-02/data", b"{not-json")
    assert dropped is None

    current = test_client.get("/api/current")
    assert current.status_code == 200
    assert len(current.json()) == 1


def test_command_returns_503_when_mqtt_offline(client):
    test_client, _ = client
    res = test_client.post(
        "/api/command",
        json={"device_id": "velesync-node-01", "command": "led_on"},
    )
    assert res.status_code == 503

    invalid_cmd = test_client.post(
        "/api/command",
        json={"device_id": "velesync-node-01", "command": "rm_rf"},
    )
    assert invalid_cmd.status_code == 422
