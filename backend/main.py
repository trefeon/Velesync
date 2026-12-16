"""Velesync IoT Telemetry & Monitoring API.

Ingests sensor telemetry over MQTT (sensors/<device_id>/data) or HTTP POST,
persists readings in SQLite via SQLAlchemy, and exposes monitoring & device
command endpoints for the web dashboard.
"""

from __future__ import annotations

import json
import logging
import math
import os
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Annotated, Literal

import paho.mqtt.client as mqtt
import uvicorn
from fastapi import Depends, FastAPI, HTTPException, Query
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator
from sqlalchemy import DateTime, Float, Integer, String, create_engine, func
from sqlalchemy.orm import DeclarativeBase, Mapped, Session, mapped_column, sessionmaker

logging.basicConfig(
    level=os.getenv("LOG_LEVEL", "INFO").upper(),
    format="%(asctime)s %(levelname)s [velesync] %(message)s",
)
logger = logging.getLogger("velesync")

MQTT_BROKER = os.getenv("MQTT_BROKER", "localhost")
MQTT_PORT = int(os.getenv("MQTT_PORT", "1883"))
MQTT_TOPIC = os.getenv("MQTT_TOPIC", "sensors/+/data")
MQTT_DISABLED = os.getenv("VELESYNC_DISABLE_MQTT", "false").lower() in {"1", "true", "yes"}
DATABASE_URL = os.getenv("DATABASE_URL", "sqlite:///./data/velesync.db")
CORS_ORIGINS = [
    origin.strip()
    for origin in os.getenv("CORS_ORIGINS", "*").split(",")
    if origin.strip()
]


def _ensure_sqlite_dir(db_url: str) -> None:
    if db_url.startswith("sqlite:///") and ":memory:" not in db_url:
        raw_path = db_url.removeprefix("sqlite:///")
        Path(raw_path).parent.mkdir(parents=True, exist_ok=True)


_ensure_sqlite_dir(DATABASE_URL)

connect_args = {"check_same_thread": False} if DATABASE_URL.startswith("sqlite") else {}
engine = create_engine(DATABASE_URL, connect_args=connect_args)
SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)


class Base(DeclarativeBase):
    pass


class SensorReading(Base):
    __tablename__ = "readings"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    device_id: Mapped[str] = mapped_column(String(64), index=True)
    temperature: Mapped[float] = mapped_column(Float)
    humidity: Mapped[float] = mapped_column(Float)
    light: Mapped[float] = mapped_column(Float)
    timestamp: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=lambda: datetime.now(UTC),
        index=True,
    )


class SensorReadingCreate(BaseModel):
    device_id: str = Field(min_length=1, max_length=64, pattern=r"^[A-Za-z0-9._-]+$")
    temperature: float = Field(ge=-50.0, le=150.0)
    humidity: float = Field(ge=0.0, le=100.0)
    light: float = Field(ge=0.0, le=100000.0)

    @field_validator("temperature", "humidity", "light")
    @classmethod
    def must_be_finite(cls, value: float) -> float:
        if not math.isfinite(value):
            raise ValueError("Sensor measurement must be finite")
        return value


def _ensure_utc(value: datetime) -> datetime:
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)


class SensorReadingOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    device_id: str
    temperature: float
    humidity: float
    light: float
    timestamp: datetime

    @field_validator("timestamp")
    @classmethod
    def ensure_utc_timestamp(cls, value: datetime) -> datetime:
        return _ensure_utc(value)


class DeviceCommand(BaseModel):
    device_id: str = Field(min_length=1, max_length=64, pattern=r"^[A-Za-z0-9._-]+$")
    command: Literal["led_on", "led_off", "status", "restart"]


class MQTTBridge:
    """Manages optional Mosquitto broker connectivity for telemetry & commands."""

    def __init__(self) -> None:
        self.connected = False
        self.client: mqtt.Client | None = None

    def _on_connect(self, client: mqtt.Client, _userdata, _flags, reason_code, _props=None) -> None:
        self.connected = reason_code == 0
        if self.connected:
            client.subscribe(MQTT_TOPIC)
            logger.info("Connected to MQTT broker %s:%s and subscribed to %s", MQTT_BROKER, MQTT_PORT, MQTT_TOPIC)
        else:
            logger.warning("MQTT connection rejected with reason code %s", reason_code)

    def _on_disconnect(self, _client, _userdata, _flags, _reason_code, _props=None) -> None:
        self.connected = False

    def _on_message(self, _client, _userdata, message: mqtt.MQTTMessage) -> None:
        ingest_mqtt_payload(message.topic, message.payload)

    def start(self) -> None:
        if MQTT_DISABLED:
            logger.info("MQTT bridge disabled via VELESYNC_DISABLE_MQTT")
            return
        try:
            client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2)
            client.on_connect = self._on_connect
            client.on_disconnect = self._on_disconnect
            client.on_message = self._on_message
            client.connect_async(MQTT_BROKER, MQTT_PORT, keepalive=60)
            client.loop_start()
            self.client = client
        except (OSError, ValueError, RuntimeError) as exc:
            logger.warning("MQTT bridge unavailable at %s:%s (%s); running HTTP-only", MQTT_BROKER, MQTT_PORT, exc)

    def stop(self) -> None:
        if self.client is not None:
            try:
                self.client.loop_stop()
                self.client.disconnect()
            except (OSError, RuntimeError) as exc:
                logger.debug("Ignoring MQTT disconnect error: %s", exc)
            self.client = None
        self.connected = False

    def publish_command(self, device_id: str, command: str) -> bool:
        if not self.client or not self.connected:
            return False
        topic = f"sensors/{device_id}/commands"
        payload = json.dumps({"command": command})
        info = self.client.publish(topic, payload, qos=1)
        info.wait_for_publish(timeout=3.0)
        return info.is_published()


mqtt_bridge = MQTTBridge()


def ingest_mqtt_payload(topic: str, raw_payload: bytes) -> SensorReading | None:
    """Validate and persist an incoming MQTT sensor message."""
    try:
        data = json.loads(raw_payload.decode("utf-8"))
        if "device_id" not in data:
            parts = topic.split("/")
            if len(parts) >= 3:
                data["device_id"] = parts[1]
        validated = SensorReadingCreate.model_validate(data)
    except (UnicodeDecodeError, json.JSONDecodeError, ValidationError, TypeError, ValueError) as exc:
        logger.warning("Discarded invalid MQTT telemetry on %s: %s", topic, exc)
        return None

    db = SessionLocal()
    try:
        reading = SensorReading(**validated.model_dump())
        db.add(reading)
        db.commit()
        db.refresh(reading)
        return reading
    finally:
        db.close()


def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


DbSession = Annotated[Session, Depends(get_db)]


@asynccontextmanager
async def lifespan(_app: FastAPI):
    Base.metadata.create_all(bind=engine)
    mqtt_bridge.start()
    try:
        yield
    finally:
        mqtt_bridge.stop()


app = FastAPI(
    title="Velesync API",
    version="1.1.0",
    description="IoT sensor telemetry ingestion, storage, and remote device control API.",
    lifespan=lifespan,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=CORS_ORIGINS,
    allow_methods=["GET", "POST", "OPTIONS"],
    allow_headers=["Content-Type"],
)


@app.get("/health")
def health_check(db: DbSession):
    total = db.query(func.count(SensorReading.id)).scalar() or 0
    return {
        "status": "ok",
        "mqtt_connected": mqtt_bridge.connected,
        "readings_count": total,
    }


@app.get("/api/current", response_model=list[SensorReadingOut])
def get_current(
    db: DbSession,
    limit: int = Query(default=10, ge=1, le=100),
):
    return (
        db.query(SensorReading)
        .order_by(SensorReading.timestamp.desc(), SensorReading.id.desc())
        .limit(limit)
        .all()
    )


@app.get("/api/stats")
def get_stats(db: DbSession):
    total = db.query(func.count(SensorReading.id)).scalar() or 0
    active_devices = db.query(func.count(func.distinct(SensorReading.device_id))).scalar() or 0
    latest = (
        db.query(SensorReading)
        .order_by(SensorReading.timestamp.desc(), SensorReading.id.desc())
        .first()
    )
    return {
        "total_readings": total,
        "active_devices": active_devices,
        "mqtt_connected": mqtt_bridge.connected,
        "last_reading_at": _ensure_utc(latest.timestamp).isoformat() if latest else None,
        "status": "online",
    }


@app.get("/api/devices")
def list_devices(db: DbSession):
    rows = (
        db.query(
            SensorReading.device_id,
            func.count(SensorReading.id).label("readings"),
            func.max(SensorReading.timestamp).label("last_seen"),
            func.avg(SensorReading.temperature).label("avg_temp"),
            func.avg(SensorReading.humidity).label("avg_humidity"),
        )
        .group_by(SensorReading.device_id)
        .order_by(func.max(SensorReading.timestamp).desc())
        .all()
    )
    return [
        {
            "device_id": row.device_id,
            "readings": row.readings,
            "last_seen": _ensure_utc(row.last_seen).isoformat() if row.last_seen else None,
            "avg_temperature": round(float(row.avg_temp), 2),
            "avg_humidity": round(float(row.avg_humidity), 1),
        }
        for row in rows
    ]


@app.get("/api/history", response_model=list[SensorReadingOut])
def get_history(
    db: DbSession,
    limit: int = Query(default=50, ge=1, le=500),
    device_id: str | None = Query(default=None, max_length=64),
):
    query = db.query(SensorReading)
    if device_id:
        query = query.filter(SensorReading.device_id == device_id)
    return (
        query.order_by(SensorReading.timestamp.desc(), SensorReading.id.desc())
        .limit(limit)
        .all()
    )


@app.post("/api/telemetry", status_code=201)
def post_telemetry(reading: SensorReadingCreate, db: DbSession):
    db_reading = SensorReading(**reading.model_dump())
    db.add(db_reading)
    db.commit()
    db.refresh(db_reading)
    return {
        "status": "persisted",
        "id": db_reading.id,
        "data": SensorReadingOut.model_validate(db_reading).model_dump(mode="json"),
    }


@app.post("/api/command")
def send_command(cmd: DeviceCommand):
    if not mqtt_bridge.connected:
        raise HTTPException(
            status_code=503,
            detail="MQTT broker is not connected; command cannot be dispatched.",
        )
    try:
        published = mqtt_bridge.publish_command(cmd.device_id, cmd.command)
    except (OSError, RuntimeError, ValueError) as exc:
        raise HTTPException(status_code=502, detail=f"MQTT publish failed: {exc}") from exc
    if not published:
        raise HTTPException(status_code=502, detail="MQTT broker did not confirm command delivery.")
    return {"status": "dispatched", "device_id": cmd.device_id, "command": cmd.command}


# Optionally serve static frontend directly during local development (when Nginx isn't in front)
_frontend_dir = Path(__file__).resolve().parent.parent / "frontend"
if _frontend_dir.is_dir() and os.getenv("VELESYNC_SERVE_FRONTEND", "false").lower() in {"1", "true", "yes"}:
    app.mount("/", StaticFiles(directory=str(_frontend_dir), html=True), name="frontend")


if __name__ == "__main__":
    uvicorn.run(
        "main:app",
        host=os.getenv("HOST", "0.0.0.0"),
        port=int(os.getenv("PORT", "8000")),
    )
