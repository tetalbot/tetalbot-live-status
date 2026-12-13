from __future__ import annotations

import asyncio
import json
import os
import secrets
import sqlite3
import time
from contextlib import contextmanager
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from aiohttp import web

COMPONENTS = ("bot", "operational", "discord", "gemini", "database")
COLUMNS = {
    "bot": "bot",
    "operational": "operational",
    "discord": "discord",
    "gemini": "gemini",
    "database": "database_status",
}
LABELS = {
    "unknown": "No data",
    "operational": "Operational",
    "irrelevant": "Irrelevant",
    "bad": "Bad",
    "critical": "Critical",
    "offline": "Offline",
}
RANK = {"unknown": -1, "operational": 0, "irrelevant": 1, "bad": 2, "critical": 3, "offline": 4}
AVAILABLE = {"operational", "irrelevant"}
VALID_REPORTED = {"operational", "irrelevant", "bad", "critical"}
VALID_COMPONENT = VALID_REPORTED | {"unknown"}
HEARTBEAT_TIMEOUT = max(60, int(os.getenv("STATUS_HEARTBEAT_TIMEOUT", "180")))
SAMPLE_VALIDITY = min(120, HEARTBEAT_TIMEOUT)
DB_PATH = Path(os.getenv("STATUS_DB_PATH", "./data/status.sqlite3"))
TOKEN = os.getenv("STATUS_REPORT_TOKEN", "")


def now_ts() -> int:
    return int(time.time())


def connect() -> sqlite3.Connection:
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(DB_PATH, timeout=15)
    db.row_factory = sqlite3.Row
    return db


@contextmanager
def database():
    db = connect()
    try:
        yield db
        db.commit()
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()


def init_db() -> None:
    with database() as db:
        db.execute("PRAGMA journal_mode=WAL")
        db.execute(
            """
            CREATE TABLE IF NOT EXISTS reports (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                reported_at INTEGER NOT NULL,
                bot TEXT NOT NULL,
                operational TEXT NOT NULL,
                discord TEXT NOT NULL,
                gemini TEXT NOT NULL,
                database_status TEXT NOT NULL
            )
            """
        )
        db.execute(
            "CREATE INDEX IF NOT EXISTS idx_reports_time ON reports(reported_at)"
        )


def validate_report(payload: Any) -> dict[str, str]:
    if not isinstance(payload, dict) or set(payload) != {"components"}:
        raise web.HTTPBadRequest(text="Invalid report")
    values = payload["components"]
    if not isinstance(values, dict) or set(values) != set(COMPONENTS):
        raise web.HTTPBadRequest(text="Invalid report")
    clean: dict[str, str] = {}
    for component in COMPONENTS:
        status = values[component]
        allowed = VALID_REPORTED if component == "bot" else VALID_COMPONENT
        if not isinstance(status, str) or status not in allowed:
            raise web.HTTPBadRequest(text="Invalid report")
        clean[component] = status
    return clean


def components_from_row(row: sqlite3.Row) -> dict[str, str]:
    return {name: row[COLUMNS[name]] for name in COMPONENTS}


def latest_report(db: sqlite3.Connection) -> sqlite3.Row | None:
    return db.execute(
        "SELECT * FROM reports ORDER BY reported_at DESC, id DESC LIMIT 1"
    ).fetchone()


def worst(values: list[str]) -> str | None:
    return max(values, key=lambda value: RANK[value]) if values else None


def build_daily_history(
    db: sqlite3.Connection, now: int, latest: sqlite3.Row | None
) -> dict[str, list[str | None]]:
    today = datetime.fromtimestamp(now, timezone.utc).date()
    first_day = today - timedelta(days=29)
    start_ts = int(
        datetime.combine(first_day, datetime.min.time(), timezone.utc).timestamp()
    )
    rows = db.execute(
        "SELECT * FROM reports WHERE reported_at >= ? AND reported_at <= ? "
        "ORDER BY reported_at, id",
        (start_ts, now),
    ).fetchall()

    by_day: dict[str, dict[str, list[str]]] = {}
    for row in rows:
        day_key = datetime.fromtimestamp(row["reported_at"], timezone.utc).date().isoformat()
        day = by_day.setdefault(day_key, {name: [] for name in COMPONENTS})
        for name, value in components_from_row(row).items():
            day[name].append(value)

    # Reconstruct missed-heartbeat intervals, including outages followed by recovery.
    bot_offline_days: set[date] = set()
    if latest is not None and int(latest["reported_at"]) + HEARTBEAT_TIMEOUT < start_ts:
        bot_offline_days.update(
            first_day + timedelta(days=offset) for offset in range(30)
        )
    for index, row in enumerate(rows):
        interval_start = int(row["reported_at"]) + HEARTBEAT_TIMEOUT
        interval_end = (
            int(rows[index + 1]["reported_at"])
            if index + 1 < len(rows)
            else now
        )
        if interval_end <= interval_start:
            continue
        first_offline_day = datetime.fromtimestamp(
            interval_start, timezone.utc
        ).date()
        last_offline_day = datetime.fromtimestamp(
            interval_end, timezone.utc
        ).date()
        day = first_offline_day
        while day <= last_offline_day:
            bot_offline_days.add(day)
            day += timedelta(days=1)

    history = {name: [] for name in COMPONENTS}
    for offset in range(30):
        current_day = first_day + timedelta(days=offset)
        key = current_day.isoformat()
        day_data = by_day.get(key, {})
        for name in COMPONENTS:
            value = worst(day_data.get(name, []))
            if name == "bot" and current_day in bot_offline_days:
                value = "offline" if value is None else worst([value, "offline"])
            history[name].append(value)
    return history


def calculate_uptime(
    db: sqlite3.Connection, component: str, now: int
) -> tuple[float | None, float]:
    """Return observed-time availability percentage and observation coverage."""
    start = now - 30 * 86400
    column = COLUMNS[component]
    rows = db.execute(
        f"SELECT reported_at, {column} AS status FROM reports "
        "WHERE reported_at >= ? AND reported_at <= ? ORDER BY reported_at, id",
        (start, now),
    ).fetchall()
    if not rows:
        if component == "bot":
            latest = latest_report(db)
            if latest is not None and int(latest["reported_at"]) + HEARTBEAT_TIMEOUT < start:
                return 0.0, 100.0
        return None, 0.0

    available_seconds = 0.0
    observed_seconds = 0.0
    for index, row in enumerate(rows):
        sample_at = int(row["reported_at"])
        next_at = int(rows[index + 1]["reported_at"]) if index + 1 < len(rows) else now
        if component == "bot":
            # The independent collector knows the process is stopped after the
            # heartbeat timeout, so that part of the window is measured downtime.
            healthy_end = min(next_at, sample_at + HEARTBEAT_TIMEOUT)
            measured_end = max(healthy_end, min(next_at, now))
            healthy_duration = max(0, healthy_end - sample_at)
            offline_duration = max(0, measured_end - healthy_end)
            observed_seconds += healthy_duration + offline_duration
            if row["status"] in AVAILABLE:
                available_seconds += healthy_duration
        else:
            if row["status"] == "unknown":
                continue
            measured_end = min(next_at, sample_at + SAMPLE_VALIDITY)
            duration = max(0, measured_end - sample_at)
            observed_seconds += duration
            if row["status"] in AVAILABLE:
                available_seconds += duration

    if observed_seconds <= 0:
        return None, 0.0
    return round(available_seconds / observed_seconds * 100, 2), round(
        observed_seconds / (30 * 86400) * 100, 2
    )


async def report(request: web.Request) -> web.Response:
    auth = request.headers.get("Authorization", "")
    supplied = auth[7:] if auth.startswith("Bearer ") else ""
    if not TOKEN or not supplied or not secrets.compare_digest(supplied, TOKEN):
        raise web.HTTPUnauthorized(text="Unauthorized")
    try:
        payload = await request.json()
    except (json.JSONDecodeError, ValueError):
        raise web.HTTPBadRequest(text="Invalid report")
    components = validate_report(payload)
    stamp = now_ts()
    with connect() as db:
        db.execute(
            """
            INSERT INTO reports
            (reported_at, bot, operational, discord, gemini, database_status)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            (
                stamp,
                components["bot"],
                components["operational"],
                components["discord"],
                components["gemini"],
                components["database"],
            ),
        )
        db.execute(
            """DELETE FROM reports
               WHERE reported_at < ?
                 AND id != (
                     SELECT id FROM reports ORDER BY reported_at DESC, id DESC LIMIT 1
                 )""",
            (stamp - 35 * 86400,),
        )
    return web.json_response({"accepted": True})


async def public_status(request: web.Request) -> web.Response:
    stamp = now_ts()
    with connect() as db:
        latest = latest_report(db)
        if latest is None:
            current = {name: "unknown" for name in COMPONENTS}
            current["bot"] = "offline"
            last_report = None
        else:
            current = components_from_row(latest)
            last_report = int(latest["reported_at"])
            if stamp - last_report > HEARTBEAT_TIMEOUT:
                current["bot"] = "offline"
        history = build_daily_history(db, stamp, latest)
        components: dict[str, dict[str, Any]] = {}
        for name in COMPONENTS:
            value = current[name]
            uptime, coverage = calculate_uptime(db, name, stamp)
            components[name] = {
                "status": value,
                "label": LABELS[value] if value else "No data",
                "history": history[name],
                "uptime": uptime,
                "coverage": coverage,
            }

    known = [value for value in current.values() if value is not None]
    overall = worst(known) if known else "offline"
    first_day = datetime.fromtimestamp(stamp, timezone.utc).date() - timedelta(days=29)
    return web.json_response(
        {
            "overall": overall,
            "overall_label": LABELS[overall],
            "components": components,
            "range": {
                "start": first_day.isoformat(),
                "end": datetime.fromtimestamp(stamp, timezone.utc).date().isoformat(),
            },
            "updated_at": last_report,
            "server_time": stamp,
        },
        headers={"Cache-Control": "no-store"},
    )


async def health(_: web.Request) -> web.Response:
    return web.json_response({"ok": True})


async def index(_: web.Request) -> web.Response:
    return web.FileResponse(Path(__file__).parent / "index.html")


async def on_startup(_: web.Application) -> None:
    await asyncio.to_thread(init_db)


def create_app() -> web.Application:
    app = web.Application(client_max_size=16 * 1024)
    app.on_startup.append(on_startup)
    app.router.add_get("/", index)
    app.router.add_get("/api/status", public_status)
    app.router.add_post("/internal/report", report)
    app.router.add_get("/health", health)
    return app


if __name__ == "__main__":
    if not TOKEN:
        raise SystemExit("STATUS_REPORT_TOKEN must be configured.")
    web.run_app(create_app(), host="0.0.0.0", port=int(os.getenv("PORT", "8080")))
