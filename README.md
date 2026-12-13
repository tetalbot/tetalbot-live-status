# TetalBot Live Status

The static public status interface for [tetalbot.online](https://tetalbot.online).

## Architecture

This repository contains the GitHub Pages website only. The monitoring logic, component probes, rolling 30-day history and status publishing run inside the TetalBot bot repository.

- `index.html`: static status interface.
- Live data: `status.json` on the `live-status-data` branch of [tetalbot/TTBeta_1.3](https://github.com/tetalbot/TTBeta_1.3).
- The bot publishes a compact JSON snapshot through the GitHub Git Database API. The data branch is force-updated with a parentless snapshot commit, so the monitoring process does not create an endless commit history.
- GitHub Pages serves the interface. The browser reads the public JSON snapshot directly from raw.githubusercontent.com. No backend server, database host, second domain or client-side secret is required.

## Components

The fixed display order is Bot Status, Operational Status, Discord API, Gemini API and Database Status.

Each component has an independent state. The overall banner reflects the worst current component without changing the others.

- Operational: healthy.
- Irrelevant: minor issue with no meaningful impact.
- Bad: degraded or intermittent.
- Critical: component is broken while the bot process is still running.
- Offline: the bot heartbeat has not been refreshed for more than 180 seconds.
- No data: no component telemetry has been collected yet.

Operational and Irrelevant count as available for uptime. Bad, Critical and Offline do not. The page shows daily history bars, uptime and monitoring coverage for the rolling 30-day window.

## Configuration

Configure `STATUS_GITHUB_TOKEN` in the TetalBot hosting environment. It must be a GitHub token with Contents read/write permission for `tetalbot/TTBeta_1.3`. Keep it private and never put it in this public website repository or browser code.

Optional bot variables:

- `STATUS_GITHUB_REPOSITORY`: defaults to `tetalbot/TTBeta_1.3`.
- `STATUS_GITHUB_BRANCH`: defaults to `live-status-data`.
- `STATUS_GITHUB_PATH`: defaults to `status.json`.
- `STATUS_REPORT_INTERVAL`: defaults to 60 seconds.
- `STATUS_GEMINI_PROBE_INTERVAL`: defaults to 300 seconds.

The website considers Bot Status Offline when the published snapshot is older than 180 seconds. A network failure between the bot and GitHub can look like a stopped bot, because GitHub Pages cannot query the FadeHosting process state directly.
