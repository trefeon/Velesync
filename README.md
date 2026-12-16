# Velesync

IoT sensor telemetry and remote device control service built with FastAPI, Eclipse Mosquitto (MQTT), SQLite, Nginx, and a lightweight browser dashboard.

Devices publish temperature, humidity, and ambient light readings over MQTT or HTTP. The backend validates bounds and stores readings in SQLite, while the web UI polls history, filters by node, and sends LED/status/reboot commands back to ESP32 nodes over MQTT.

![Velesync telemetry dashboard](docs/dashboard.png)

## Architecture

```mermaid
flowchart LR
    ESP["ESP32 / Simulator"] -->|"MQTT sensors/device/data"| MQTT["Mosquitto Broker :1883"]
    ESP -.->|"HTTP POST fallback"| API
    MQTT <-->|"Telemetry and Commands"| API["FastAPI Backend :8000"]
    API <--> DB[("SQLite DB")]
    Browser["Web Dashboard"] <-->|"HTTP :8080"| Nginx["Nginx Reverse Proxy"]
    Nginx -->|"Static HTML/JS"| Browser
    Nginx -->|"/api and /health"| API
```

## Components

| Layer | Implementation | Role |
| :--- | :--- | :--- |
| API & Ingestion | FastAPI, Pydantic v2, SQLAlchemy 2, Paho MQTT | Validates sensor payloads, persists readings, dispatches MQTT commands |
| Storage | SQLite (mounted Docker volume) | Stores timestamped telemetry readings per `device_id` |
| Message Broker | Eclipse Mosquitto 2.0 | Handles device pub/sub topics (`sensors/<device_id>/data` and `/commands`) |
| Reverse Proxy & UI | Nginx + vanilla HTML/CSS/JS + Chart.js | Serves static dashboard and proxies `/api/` and `/health` |
| Edge Firmware | ESP32 Arduino (`firmware/esp32-sensor.ino`) | Reads DHT22 + LDR sensors and listens for remote commands |
| Verification | `ruff`, `pytest`, GitHub Actions | Lints code, runs API/MQTT tests, validates `docker-compose.yml` |

## Quick Start (Docker Compose)

1. Copy the sample environment file:
   ```bash
   cp .env.example .env
   ```
2. Start Mosquitto, FastAPI, and Nginx:
   ```bash
   docker compose up --build -d
   ```
3. Send simulated telemetry (uses MQTT when available, falls back to HTTP):
   ```bash
   python scripts/simulate_device.py --device-id velesync-node-01 --interval 2
   ```
4. Open the dashboard at `http://localhost:8080` (or API docs at `http://localhost:8000/docs`).

## Local Development (Without Docker)

Run the backend directly in HTTP-only mode while serving the frontend locally:

```bash
python -m venv .venv
source .venv/bin/activate  # Windows PowerShell: .venv\Scripts\Activate.ps1
pip install -r backend/requirements-dev.txt

VELESYNC_DISABLE_MQTT=true VELESYNC_SERVE_FRONTEND=true \
  uvicorn main:app --app-dir backend --reload --port 8000
```

In a second terminal, push test readings over HTTP:

```bash
python scripts/simulate_device.py --http-only --device-id velesync-node-01 --count 20 --interval 0.5
```

Then open `http://localhost:8000`.

## Running Tests and Lint

```bash
ruff check backend/main.py scripts/simulate_device.py tests/test_api.py
pytest -v
```

## API Endpoints

| Method | Path | Description |
| :--- | :--- | :--- |
| `GET` | `/health` | Service health, MQTT broker connectivity, and stored row count |
| `POST` | `/api/telemetry` | Ingest a validated sensor reading over HTTP (`201 Created`) |
| `GET` | `/api/current?limit=10` | Return the latest readings across all nodes |
| `GET` | `/api/history?limit=50&device_id=...` | Query historical readings, optionally filtered by `device_id` |
| `GET` | `/api/devices` | List active devices with reading count, averages, and last-seen timestamp |
| `GET` | `/api/stats` | Aggregate fleet metrics and MQTT status |
| `POST` | `/api/command` | Dispatch `led_on`, `led_off`, `status`, or `restart` via MQTT (returns `503` if broker is offline) |

## MQTT Topics

- Telemetry uplink: `sensors/<device_id>/data`
  ```json
  {"device_id": "velesync-node-01", "temperature": 26.4, "humidity": 55.2, "light": 410.0}
  ```
- Command downlink: `sensors/<device_id>/commands`
  ```json
  {"command": "led_on"}
  ```

## ESP32 Firmware

1. Edit `firmware/config.h` with your Wi-Fi credentials, broker IP, and `DEVICE_ID`.
2. Install Arduino libraries: `PubSubClient`, `ArduinoJson`, and `DHT sensor library`.
3. Flash `firmware/esp32-sensor.ino` to an ESP32 board wired with a DHT22 sensor (GPIO 4) and LDR (GPIO 34).

## Security and License

- Security considerations and deployment hardening notes are documented in [SECURITY.md](SECURITY.md).
- Released under the [MIT License](LICENSE).
