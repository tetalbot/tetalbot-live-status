import os
import tempfile
import unittest
from unittest.mock import patch

from aiohttp.test_utils import TestClient, TestServer

import server


class StatusServiceTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.db_path = os.path.join(self.temp.name, "status.sqlite3")
        self.env = patch.multiple(
            server,
            DB_PATH=__import__("pathlib").Path(self.db_path),
            TOKEN="test-secret",
            HEARTBEAT_TIMEOUT=180,
            SAMPLE_VALIDITY=120,
        )
        self.env.start()
        server.init_db()
        self.client = TestClient(TestServer(server.create_app()))
        await self.client.start_server()

    async def asyncTearDown(self):
        await self.client.close()
        self.env.stop()
        self.temp.cleanup()

    async def test_report_requires_authentication(self):
        response = await self.client.post("/internal/report", json={"components": {}})
        self.assertEqual(response.status, 401)

    async def test_public_api_does_not_expose_diagnostics(self):
        response = await self.client.get("/api/status")
        self.assertEqual(response.status, 200)
        data = await response.json()
        self.assertEqual(
            list(data["components"]),
            ["bot", "operational", "discord", "gemini", "database"],
        )
        self.assertEqual(data["components"]["bot"]["status"], "offline")
        serialized = str(data).lower()
        self.assertNotIn("error", serialized)
        self.assertNotIn("log", serialized)

    async def test_report_rejects_extra_fields_and_invalid_status(self):
        headers = {"Authorization": "Bearer test-secret"}
        invalid = {"components": {
            "bot": "offline", "operational": "operational", "discord": "operational",
            "gemini": "operational", "database": "operational",
        }}
        response = await self.client.post("/internal/report", json=invalid, headers=headers)
        self.assertEqual(response.status, 400)
        invalid["components"]["bot"] = "operational"
        invalid["diagnostics"] = "do not accept"
        response = await self.client.post("/internal/report", json=invalid, headers=headers)
        self.assertEqual(response.status, 400)

    async def test_authenticated_report_updates_public_status(self):
        headers = {"Authorization": "Bearer test-secret"}
        payload = {"components": {
            "bot": "operational", "operational": "operational", "discord": "operational",
            "gemini": "bad", "database": "operational",
        }}
        response = await self.client.post("/internal/report", json=payload, headers=headers)
        self.assertEqual(response.status, 200)
        public = await self.client.get("/api/status")
        data = await public.json()
        self.assertEqual(data["components"]["gemini"]["status"], "bad")
        self.assertEqual(data["overall"], "bad")
        self.assertEqual(len(data["components"]["gemini"]["history"]), 30)


    async def test_historical_bot_outage_is_recorded_after_recovery(self):
        now = server.now_ts()
        with server.database() as db:
            for stamp in (now - 3600, now - 100):
                db.execute(
                    """INSERT INTO reports
                    (reported_at, bot, operational, discord, gemini, database_status)
                    VALUES (?, 'operational', 'operational', 'operational', 'operational', 'operational')""",
                    (stamp,),
                )
            latest = server.latest_report(db)
            history = server.build_daily_history(db, now, latest)
        self.assertEqual(history["bot"][-1], "offline")
        self.assertEqual(history["gemini"][-1], "operational")


    async def test_stopped_bot_remains_offline_across_full_history_window(self):
        now = server.now_ts()
        with server.database() as db:
            db.execute(
                """INSERT INTO reports
                (reported_at, bot, operational, discord, gemini, database_status)
                VALUES (?, 'operational', 'operational', 'operational', 'operational', 'operational')""",
                (now - 40 * 86400,),
            )
            latest = server.latest_report(db)
            history = server.build_daily_history(db, now, latest)
            uptime, coverage = server.calculate_uptime(db, "bot", now)
        self.assertTrue(all(value == "offline" for value in history["bot"]))
        self.assertEqual(uptime, 0.0)
        self.assertEqual(coverage, 100.0)

    async def test_unknown_component_report_is_accepted_as_no_data(self):
        headers = {"Authorization": "Bearer test-secret"}
        payload = {"components": {
            "bot": "operational", "operational": "operational", "discord": "operational",
            "gemini": "unknown", "database": "operational",
        }}
        response = await self.client.post("/internal/report", json=payload, headers=headers)
        self.assertEqual(response.status, 200)
        public = await self.client.get("/api/status")
        data = await public.json()
        self.assertEqual(data["components"]["gemini"]["label"], "No data")
        self.assertIsNone(data["components"]["gemini"]["uptime"])

    async def test_stale_heartbeat_only_marks_bot_offline(self):
        with server.database() as db:
            old = server.now_ts() - 500
            db.execute(
                """INSERT INTO reports
                (reported_at, bot, operational, discord, gemini, database_status)
                VALUES (?, 'operational', 'operational', 'operational', 'critical', 'operational')""",
                (old,),
            )
        response = await self.client.get("/api/status")
        data = await response.json()
        self.assertEqual(data["components"]["bot"]["status"], "offline")
        self.assertEqual(data["components"]["gemini"]["status"], "critical")


if __name__ == "__main__":
    unittest.main()
