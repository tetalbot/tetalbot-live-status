# TetalBot Live Status

The public status page and its independent status collector for [tetalbot.online](https://tetalbot.online).

## Architecture

This repository is public. It contains application code only, never the reporting token or other secrets.

- `index.html`: public status page.
- `server.py`: HTTP service, private authenticated report endpoint, public read-only API, SQLite history.
- The service runs independently of TetalBot. It detects a stopped bot through missing heartbeats.
- The public API returns only component states, 30-day daily history, uptime and timestamps. It never returns logs, errors or diagnostic details.

## Components

The public order is fixed: Bot Status, Operational Status, Discord API, Gemini API, Database Status.

Each component has its own status. The overall banner reflects the worst current component without changing any individual component.

- Operational: healthy.
- Irrelevant: minor issue with no meaningful impact.
- Bad: degraded or intermittent.
- Critical: component is broken while the bot process is still running.
- Offline: the TetalBot process itself is stopped. This is derived by the independent collector when heartbeats expire, not reported by an individual component.

Missing component observations are shown as No data, not Offline.

Operational and Irrelevant count as available for uptime. Bad, Critical and Offline do not. Uptime is calculated from observed monitoring intervals; unobserved periods are excluded rather than falsely counted as healthy.

## Run locally

Python 3.11+:

```bash
python -m venv .venv
. .venv/bin/activate
pip install -r requirements.txt
export STATUS_REPORT_TOKEN="$(python -c 'import secrets; print(secrets.token_urlsafe(48))')"
python server.py
```

The service listens on `0.0.0.0:$PORT` (default 8080). Set `STATUS_REPORT_TOKEN` in the status host and in the bot host separately. Never commit it.

## API

- `GET /api/status`: public status snapshot.
- `POST /internal/report`: authenticated report. Requires `Authorization: Bearer <token>`.
- `GET /health`: service health check.

Report body:

```json
{
  "components": {
    "bot": "operational",
    "operational": "operational",
    "discord": "operational",
    "gemini": "bad",
    "database": "operational"
  }
}
```

The bot field accepts Operational, Irrelevant, Bad or Critical. Offline is collector-owned and is set only when the bot heartbeat expires. Component fields accept Operational, Irrelevant, Bad or Critical. A missing component observation is shown as No data, not Offline. The bot reporter uses No data until it has enough observations.

## Configuration

- `STATUS_REPORT_TOKEN`: required secret used to authenticate bot reports.
- `STATUS_DB_PATH`: persistent SQLite database path (default `./data/status.sqlite3`).
- `STATUS_HEARTBEAT_TIMEOUT`: seconds without a report before Bot Status becomes Offline (default 180).
- `PORT`: HTTP port (default 8080).

Mount persistent storage for the SQLite database in production. The status service must be deployed independently of the bot process. GitHub Pages alone cannot run this backend.

## Deployment

Deploy this repository to a Python-capable host, attach `tetalbot.online` to that service, and configure the environment variables above. Do not configure a second domain or expose the internal reporting token in frontend code.

## Connect the bot

In the TetalBot hosting environment, set:

- `STATUS_REPORT_URL=https://tetalbot.online/internal/report`
- `STATUS_REPORT_TOKEN=<the same secret configured on the status host>`
- `STATUS_REPORT_INTERVAL=60`
- `STATUS_GEMINI_PROBE_INTERVAL=300`

The bot reports every 60 seconds. It measures Discord REST health with a lightweight user lookup, database health with `SELECT 1`, and Gemini service latency/failures through the shared Gemini key router. A small Gemini probe runs every five minutes so the service is still measured when the bot is quiet. The probe uses the existing key router and does not reveal key names or model assignments.

Generate a long random token once and configure it as `STATUS_REPORT_TOKEN` in both hosting environments. Do not put it in this repository, frontend JavaScript, GitHub Actions source, or any public documentation.

## Offline detection limitation

Bot Status becomes Offline after 180 seconds without a heartbeat. This is the independent collector's process-liveness signal. A complete network failure between the bot host and the status host can look identical to a stopped process. To prove a FadeHosting Stop action separately from a network-path failure, the collector would need an authenticated FadeHosting instance-state integration. The public page does not expose this uncertainty as diagnostic text.
