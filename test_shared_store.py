from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from datetime import datetime, timedelta
from hashlib import sha256
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Barrier
from unittest import TestCase, mock, skipUnless
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit
from uuid import uuid4

from shared_store import SharedScheduleStore
from top_level import LocalDemoClient, SharedScheduleClient
from ui.employee_access import EmployeeClient, password_hash, verify_password


def leave(client, request_id, version):
    return client.submit_leave_event(request_id, dict(
        employee_id="E1", start_at="2026-11-28T09:00:00+08:00",
        end_at="2026-11-28T11:00:00+08:00",
    ), version)


def pending(response):
    invitation, = [row for row in response["data"]["invitations"] if row["status"] == "pending"]
    return invitation


class SharedStoreTests(TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "state.sqlite3"

    def client(self, **options):
        return SharedScheduleClient(SharedScheduleStore(sqlite_path=self.path), **options)

    def assert_uninitialized(self):
        self.assertFalse(self.path.exists())

    def test_separate_sessions_and_restart_see_the_same_schedule(self):
        first, second = self.client(), self.client()
        self.assert_uninitialized()
        self.assertEqual(first.get_dashboard_state()["version"], 0)
        submitted = leave(first, "leave", 0)
        self.assertTrue(submitted["ok"])
        invitation = pending(second.get_dashboard_state())
        accepted = second.handle_candidate_reply("accept", invitation["id"],
                                                invitation["employee_id"], "yes",
                                                expected_version=1)
        self.assertTrue(accepted["ok"])
        self.assertEqual(first.get_revision(), 2)
        with mock.patch("top_level._seed", side_effect=AssertionError("seed must run only once")):
            reopened = self.client()
            current = reopened.get_dashboard_state()
            self.assertEqual(current["version"], 2)
            self.assertEqual(current["data"]["gaps"], [])
            self.assertEqual(len(current["data"]["change_orders"]), 1)
            self.assertEqual(current["data"]["metrics"]["replacement_increment"], 6000)
            self.assertFalse(reopened.reset_demo_scenario("reset", expected_version=2)["ok"])
            self.assertEqual(reopened.get_revision(), 2)

    def test_credentials_migrate_once_and_database_changes_take_effect(self):
        initial = leave(self.client(), "preserved-leave", 0)
        self.assertTrue(initial["ok"])
        original = password_hash("previous-password")
        override = password_hash("new-password")
        existing = self.client()
        self.assertTrue(existing.set_employee_credential("E2", override))
        legacy = {"E1": original, "E2": original, "E3": "plaintext", "missing-id": original}
        old_session = sha256(original.encode()).digest()
        migrated = self.client(legacy_credentials=legacy)
        self.assertTrue(verify_password("previous-password", migrated.get_employee_credential("E1")))
        self.assertEqual(migrated.get_employee_credential("E2"), override)
        self.assertIsNone(migrated.get_employee_credential("E3"))
        self.assertIsNone(migrated.get_employee_credential("missing-id"))
        self.assertFalse(migrated.set_employee_credential("missing-id", override))
        with self.assertRaises(ValueError):
            migrated.set_employee_credential("E2", "plaintext")
        self.assertEqual(migrated.get_employee_dashboard_state("E1", old_session)["version"], initial["version"])

        self.assertTrue(existing.set_employee_credential("E1", override))
        self.assertIsNone(migrated.get_employee_dashboard_state("E1", old_session))
        revoked_client = EmployeeClient(migrated, "E1", fingerprint=old_session)
        self.assertEqual(revoked_client.update_employee_checkin("revoked", {}, initial["version"])["code"],
                         "FORBIDDEN")
        new_session = sha256(override.encode()).digest()
        self.assertEqual(migrated.get_employee_dashboard_state("E1", new_session)["data"]["events"],
                         initial["data"]["events"])
        self.assertTrue(existing.set_employee_credential("E1", None))
        reopened = self.client(legacy_credentials=legacy)
        self.assertIsNone(reopened.get_employee_dashboard_state("E1", new_session))
        self.assertIsNone(reopened.get_employee_credential("E1"))

    def test_credentials_require_matching_current_roster_record(self):
        manager = self.client()
        viewer = self.client()
        e1_hash = password_hash("e1-test-password")
        e2_hash = password_hash("e2-test-password")
        self.assertTrue(manager.set_employee_credential("E1", e1_hash))
        self.assertTrue(manager.set_employee_credential("E2", e2_hash))
        fingerprint = sha256(e1_hash.encode()).digest()
        self.assertIsNone(viewer.get_employee_dashboard_state("E2", fingerprint))
        self.assertIsNotNone(viewer.get_employee_dashboard_state("E1", fingerprint))

        def introduce_duplicate(document):
            state = document["state"]
            duplicate = next(dict(row, name="重复工号") for row in state["employees"] if row["id"] == "E1")
            state["employees"].append(duplicate)
            state["version"] += 1
            return document, None

        manager._store.update(introduce_duplicate)
        self.assertIsNone(viewer.get_employee_credential("E1"))
        self.assertIsNone(viewer.get_employee_dashboard_state("E1", fingerprint))
        self.assertFalse(manager.set_employee_credential("E1", e1_hash))

        def remove_employee(document):
            state = document["state"]
            state["employees"] = [row for row in state["employees"] if row["id"] != "E1"]
            state["version"] += 1
            return document, None

        manager._store.update(remove_employee)
        self.assertIsNone(viewer.get_employee_credential("E1"))
        self.assertIsNone(viewer.get_employee_dashboard_state("E1", fingerprint))
        session = EmployeeClient(viewer, "E1", fingerprint=fingerprint)
        self.assertEqual(session.update_employee_checkin("removed", {}, 2)["code"], "FORBIDDEN")
        self.assertTrue(verify_password("e2-test-password", viewer.get_employee_credential("E2")))

    def test_dashboard_reuses_cached_version_and_reloads_after_another_writer(self):
        first, second = self.client(), self.client()
        initial = first.get_dashboard_state()
        initial["data"]["employees"].clear()
        with mock.patch("top_level._projection", side_effect=AssertionError("unchanged revision")):
            self.assertTrue(first.get_dashboard_state()["data"]["employees"])
            self.assertEqual(first.get_preview_state(displayed_version=initial["version"])["version"],
                             initial["version"])
        changed = leave(second, "cache-leave", initial["version"])
        self.assertTrue(changed["ok"])
        latest = first.get_dashboard_state()
        self.assertEqual(latest["version"], changed["version"])
        self.assertEqual(latest["data"]["events"], changed["data"]["events"])

    def test_legacy_workspace_restores_history_without_replacing_user_data(self):
        former = LocalDemoClient()
        self.assertTrue(leave(former, "existing-leave", 0)["ok"])
        old = deepcopy(former._state)
        # Simulate a workspace initialized when the sample only provided Sat–Mon.
        start = "2026-11-28"
        for key in ("shifts", "schedule"):
            old[key] = [row for row in old[key] if row["start_at"][:10] >= start]
        for key in ("original", "after_leave"):
            old["snapshots"][key] = [row for row in old["snapshots"][key] if row["start_at"][:10] >= start]
        rules = old["rules"]
        rules["coverage_requirements"] = [
            row for row in rules["coverage_requirements"] if row["start_at"][:10] >= start
        ]
        window = next(row for row in rules["coverage_requirements"] if row["store_id"] == "S1")
        def monday(row):
            return dict(row, **{key: (datetime.fromisoformat(row[key]) + timedelta(days=2)).isoformat()
                                for key in ("start_at", "end_at")})
        rules["coverage_requirements"].append(monday(window))
        future = dict(monday(old["shifts"][0]), id="old-monday", store_id="S1")
        old["shifts"].append(future)
        old["schedule"].append(future)

        store = self.client()._store
        store.initialize(lambda: deepcopy(old))
        def add_history(document):
            document["state"]["version"] += 1
            document["history"] = deepcopy(former._history)
            return document, None
        store.update(add_history)
        before = store.read()

        reopened = self.client()
        dashboard = reopened.get_dashboard_state()
        document = reopened._store.read()
        restored = document["state"]["historical_roster_dates"]
        expected = ["2026-11-%d" % day for day in range(23, 28)]
        self.assertEqual(restored, expected)
        self.assertEqual(dashboard["data"]["schedule_dates"],
                         expected + ["2026-11-28", "2026-11-29", "2026-11-30"])
        self.assertEqual(document["history"], before["history"])
        state = document["state"]
        self.assertEqual(state["version"], before["state"]["version"] + 1)
        self.assertEqual({key: value for key, value in state.items()
                          if key not in ("version", "historical_roster_dates")},
                         {key: value for key, value in before["state"].items() if key != "version"})
        self.assertTrue(dashboard["data"]["payroll_by_date"][expected[0]]["historical"])
        self.assertTrue(dashboard["data"]["historical_schedule"])
        self.assertIn("old-monday", {row["id"] for row in dashboard["data"]["schedule"]})
        self.assertFalse(any(row["role"] == "historical_work" for row in state["shifts"]))
        self.assertEqual(self.client().get_revision(), state["version"])

    def test_simultaneous_writers_do_not_overwrite_or_duplicate(self):
        first, second = self.client(), self.client()
        barrier = Barrier(2)

        def submit(client, request):
            barrier.wait(timeout=5)
            return leave(client, request, 0)

        with ThreadPoolExecutor(max_workers=2) as pool:
            futures = [pool.submit(submit, client, request)
                       for client, request in [(first, "first"), (second, "second")]]
            responses = [future.result(timeout=20) for future in futures]
        self.assertCountEqual([response["code"] for response in responses],
                              ["OK", "VERSION_CONFLICT"])
        key = ("first", "second")[1 if responses[1]["ok"] else 0]
        reopened = self.client()
        self.assertTrue(leave(reopened, key, 0)["ok"])
        current = reopened.get_dashboard_state()
        self.assertEqual(current["version"], 1)
        self.assertEqual(len(current["data"]["events"]), 1)
        self.assertFalse(leave(reopened, "no-version", None)["ok"])


@skipUnless(os.getenv("SHIXUN_TEST_POSTGRES_URL"), "requires a disposable PostgreSQL test database")
class PostgreSQLSharedStoreTests(SharedStoreTests):
    def setUp(self):
        import psycopg
        from psycopg import sql

        base_url = os.environ["SHIXUN_TEST_POSTGRES_URL"]
        schema = "test_shixun_" + uuid4().hex
        with psycopg.connect(base_url) as conn:
            conn.execute(sql.SQL("CREATE SCHEMA {}").format(sql.Identifier(schema)))

        def cleanup():
            with psycopg.connect(base_url) as conn:
                conn.execute(sql.SQL("DROP SCHEMA {} CASCADE").format(sql.Identifier(schema)))

        self.addCleanup(cleanup)
        url = urlsplit(base_url)
        query = dict(parse_qsl(url.query))
        query["options"] = "-csearch_path=" + schema
        self.url = urlunsplit(url._replace(query=urlencode(query)))

    def assert_uninitialized(self):
        import psycopg
        with psycopg.connect(self.url) as conn:
            self.assertIsNone(conn.execute("SELECT to_regclass('shixun_workspace')").fetchone()[0])

    def client(self, **options):
        return SharedScheduleClient(SharedScheduleStore(database_url=self.url), **options)
