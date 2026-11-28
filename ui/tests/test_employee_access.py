import tempfile
import unittest
from pathlib import Path

from shared_store import SharedScheduleStore
from top_level import SharedScheduleClient
from ui.employee_access import EmployeeClient, password_hash, verify_password


class EmployeeAccessTests(unittest.TestCase):
    def test_password_verification(self):
        encoded = password_hash("test-password")
        self.assertTrue(verify_password("test-password", encoded))
        self.assertFalse(verify_password("wrong", encoded))
        self.assertFalse(verify_password("test-password", ""))
        self.assertNotEqual(password_hash("test-password"), encoded)

    def test_employee_leave_is_bound_to_identity_and_visible_to_manager(self):
        with tempfile.TemporaryDirectory() as directory:
            path = str(Path(directory) / "shared.sqlite3")
            manager = SharedScheduleClient(SharedScheduleStore(sqlite_path=path))
            employee_backend = SharedScheduleClient(SharedScheduleStore(sqlite_path=path))
            employee = EmployeeClient(employee_backend, "E1")
            initial = manager.get_dashboard_state()
            scope = initial["data"]["demo_leave_scope"]
            payload = dict(employee_id="E1", start_at=scope["start_at"], end_at=scope["end_at"], reason="个人事务")
            for invalid in (dict(payload, employee_id="E2"), dict(payload, message="替别人请假")):
                response = employee.submit_leave_event("forged", invalid, expected_version=initial["version"])
                self.assertEqual(response["code"], "FORBIDDEN")
            self.assertEqual(manager.get_revision(), initial["version"])
            response = employee.submit_leave_event("employee-leave", payload, expected_version=initial["version"])
            self.assertTrue(response["ok"], response)
            self.assertNotIn("data", response)
            current = manager.get_dashboard_state()
            self.assertGreater(current["version"], initial["version"])
            self.assertEqual(current["data"]["events"][0]["employee_id"], "E1")
            self.assertTrue(current["data"]["gaps"])
            employee.submit_leave_event("employee-leave", payload, expected_version=initial["version"])
            self.assertEqual(manager.get_revision(), current["version"])


if __name__ == "__main__":
    unittest.main()
