"""Employee credentials and commands bound to the signed-in employee."""
from functools import lru_cache
from hashlib import pbkdf2_hmac, sha256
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
    def __init__(self, client, employee_id, *, fingerprint=None):
        self.client = client
        self.employee_id = employee_id
        self.fingerprint = fingerprint

    def _run(self, command, *args, **kwargs):
        if self.fingerprint is not None:
            encoded = self.client.get_employee_credential(self.employee_id)
            if not encoded or not compare_digest(self.fingerprint, sha256(encoded.encode()).digest()):
                return dict(ok=False, code="FORBIDDEN", message="登录凭据已更新，请重新登录。", questions=[])
        response = command(*args, **kwargs)
        # The employee action returns status only. Manager projections stay server-side.
        return {key: value for key, value in response.items() if key != "data"}

    def submit_leave_event(self, request_id, payload, expected_version=None):
        if (not isinstance(payload, dict) or payload.get("employee_id") != self.employee_id
                or set(payload) - {"employee_id", "start_at", "end_at", "reason"}):
            return dict(ok=False, code="FORBIDDEN", message="请使用自己的账号提交请假。", questions=[])
        return self._run(self.client.submit_leave_event, request_id, payload, expected_version=expected_version)

    def update_employee_checkin(self, request_id, payload, expected_version=None):
        return self._run(self.client.update_employee_checkin, request_id, self.employee_id, payload,
                         expected_version=expected_version)

    def reply_to_invitation(self, request_id, invitation_id, answer, reason="", start_at=None,
                            end_at=None, expected_version=None):
        return self._run(self.client.handle_candidate_reply, request_id, invitation_id, self.employee_id,
                         answer, reason=reason, start_at=start_at, end_at=end_at,
                         expected_version=expected_version)


def main():
    from argparse import ArgumentParser
    from getpass import getpass
    import os

    from shared_store import SharedScheduleStore, StoreUnavailable
    from top_level import SharedScheduleClient

    parser = ArgumentParser(description="在共享数据库中开通、重置或停用员工登录。")
    parser.add_argument("employee_id", help="员工档案中的工号")
    parser.add_argument("--disable", action="store_true", help="停用员工登录")
    args = parser.parse_args()
    try:
        store = SharedScheduleStore(database_url=os.getenv("SHIXUN_DATABASE_URL"),
                                    sqlite_path=os.getenv("SHIXUN_SQLITE_PATH"))
        encoded = None
        if not args.disable:
            password = getpass("新密码：")
            if not password or password != getpass("再次输入新密码："):
                parser.error("密码不能为空，两次输入须一致。")
            encoded = password_hash(password)
        if not SharedScheduleClient(store).set_employee_credential(args.employee_id.strip(), encoded):
            parser.error("未找到该工号对应的员工档案或现有登录账号。")
    except (StoreUnavailable, ValueError) as error:
        parser.error(str(error))
    print("员工登录已停用。" if args.disable else "员工登录凭据已保存。")


if __name__ == "__main__":
    main()
