"""Employee credentials and commands bound to the signed-in employee."""
from functools import lru_cache
from hashlib import pbkdf2_hmac
from hmac import compare_digest
from secrets import token_hex


def password_hash(password, salt=None):
    salt = salt or token_hex(16)
    digest = pbkdf2_hmac("sha256", password.encode(), salt.encode(), 260000).hex()
    return f"pbkdf2_sha256${salt}${digest}"


def verify_password(password, encoded):
    parts = encoded.split("$")
    return (len(parts) == 3 and parts[0] == "pbkdf2_sha256"
            and compare_digest(password_hash(password, parts[1]), encoded))


@lru_cache(maxsize=256)
def demo_credential(employee_id):
    return password_hash(f"{employee_id}-2026")


class EmployeeClient:
    def __init__(self, client, employee_id):
        self.client = client
        self.employee_id = employee_id

    def submit_leave_event(self, request_id, payload, expected_version=None):
        if (not isinstance(payload, dict) or payload.get("employee_id") != self.employee_id
                or set(payload) - {"employee_id", "start_at", "end_at", "reason"}):
            return dict(ok=False, code="FORBIDDEN", message="请使用自己的账号提交请假。", questions=[])
        response = self.client.submit_leave_event(request_id, payload, expected_version=expected_version)
        # The employee action returns status only. Manager projections stay server-side.
        return {key: value for key, value in response.items() if key != "data"}

    def update_employee_checkin(self, request_id, payload, expected_version=None):
        response = self.client.update_employee_checkin(request_id, self.employee_id, payload, expected_version)
        return {key: value for key, value in response.items() if key != "data"}

    def reply_to_invitation(self, request_id, invitation_id, answer, reason="", start_at=None,
                            end_at=None, expected_version=None):
        response = self.client.handle_candidate_reply(
            request_id, invitation_id, self.employee_id, answer, reason=reason,
            start_at=start_at, end_at=end_at, expected_version=expected_version)
        return {key: value for key, value in response.items() if key != "data"}
