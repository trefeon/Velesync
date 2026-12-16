#!/usr/bin/env python3
"""Simulate an ESP32 telemetry node publishing over MQTT with HTTP fallback."""

from __future__ import annotations

import argparse
import json
import random
import time
import urllib.error
import urllib.request

try:
    import paho.mqtt.client as mqtt

    HAS_MQTT = True
except ImportError:
    HAS_MQTT = False


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Simulate Velesync IoT sensor readings.")
    parser.add_argument("--broker", default="localhost", help="MQTT broker host (default: localhost)")
    parser.add_argument("--port", type=int, default=1883, help="MQTT broker port (default: 1883)")
    parser.add_argument("--api", default="http://localhost:8000/api/telemetry", help="HTTP fallback endpoint")
    parser.add_argument("--device-id", default="velesync-node-01", help="Simulated device ID")
    parser.add_argument("--interval", type=float, default=3.0, help="Seconds between readings (default: 3.0)")
    parser.add_argument("--count", type=int, default=0, help="Stop after N readings (0 = run forever)")
    parser.add_argument("--http-only", action="store_true", help="Skip MQTT and push directly via HTTP")
    return parser


def post_http(api_url: str, payload: dict) -> str:
    body = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(
        api_url,
        data=body,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=5) as resp:
            return f"HTTP {resp.status}"
    except urllib.error.URLError as exc:
        return f"HTTP error: {exc}"


def main() -> None:
    args = build_parser().parse_args()
    topic = f"sensors/{args.device_id}/data"
    mqtt_client = None

    if HAS_MQTT and not args.http_only:
        try:
            client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2)
            client.connect(args.broker, args.port, keepalive=10)
            client.loop_start()
            mqtt_client = client
            print(f"Connected to MQTT {args.broker}:{args.port} (topic: {topic})")
        except (OSError, ValueError, RuntimeError):
            print(f"MQTT unavailable at {args.broker}:{args.port}; using HTTP endpoint {args.api}")

    base_temp = 26.2
    base_humidity = 54.0
    sent = 0

    try:
        while args.count == 0 or sent < args.count:
            temp = round(base_temp + random.uniform(-1.1, 1.4), 2)
            humidity = round(base_humidity + random.uniform(-3.0, 3.5), 1)
            light = round(random.uniform(310.0, 520.0), 1)
            payload = {
                "device_id": args.device_id,
                "temperature": temp,
                "humidity": humidity,
                "light": light,
            }

            if mqtt_client is not None:
                info = mqtt_client.publish(topic, json.dumps(payload), qos=1)
                info.wait_for_publish(timeout=3.0)
                transport = "MQTT" if info.is_published() else post_http(args.api, payload)
            else:
                transport = post_http(args.api, payload)

            sent += 1
            print(f"[{sent}] {transport} | {args.device_id} | {temp} C | {humidity}% | {light} lx")
            if args.count == 0 or sent < args.count:
                time.sleep(max(0.0, args.interval))
    except KeyboardInterrupt:
        print("\nSimulator stopped.")
    finally:
        if mqtt_client is not None:
            mqtt_client.loop_stop()
            mqtt_client.disconnect()


if __name__ == "__main__":
    main()
