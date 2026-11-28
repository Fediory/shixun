"""Read-only interpretation of a reply bound to one staffing invitation."""

import re
from datetime import datetime, timedelta

from .llm_client import get_default_model_client
from .parser import _time_from_text


def parse_candidate_reply(message, invitation, model_client=None):
    message = message.strip() if isinstance(message, str) else ""
    fields = {"answer": "unknown", "reason": message}
    source = "rules"
    assignment = invitation.get("assignment")
    if not message or not assignment:
        return _result(fields, source)
    start, end = (datetime.fromisoformat(assignment[key]) for key in ("start_at", "end_at"))
    midnight = start.replace(hour=0, minute=0, second=0, microsecond=0)
    times = _time_from_text(message, allow_minutes=True)
    if any(word in message for word in ("不行", "不能", "不可以")) and any(word in message for word in ("可以", "能来", "能补")):
        return _result(fields, source)
    if "?" in message or "？" in message or any(word in message for word in (
            "可能", "也许", "不确定", "能否", "可以吗", "能不能", "我和", "我们", "各顶", "各补")):
        return _result(fields, source)
    if any(word in message for word in ("来不了", "不能来", "没空", "拒绝", "不行")):
        fields["answer"] = "no"
    elif times:
        left, right = (midnight + timedelta(hours=value) for value in times)
        fields.update(answer="partial", start_at=left.isoformat(), end_at=right.isoformat())
    elif "晚半小时" in message or "晚30分钟" in message:
        fields.update(answer="partial", start_at=(start + timedelta(minutes=30)).isoformat(), end_at=end.isoformat())
    else:
        # Normalise a standalone Chinese clock using the existing time parser.
        boundary = re.search(r"([零一二两三四五六七八九十\d:]+)点?(之前|以前|之后|以后|前|后)", message)
        if boundary:
            parsed = _time_from_text("0点到" + boundary[1] + "点", allow_minutes=True)
            if parsed:
                point = midnight + timedelta(hours=parsed[1])
                if boundary[2] in ("之前", "以前", "前"):
                    fields.update(answer="partial", start_at=start.isoformat(), end_at=point.isoformat())
                else:
                    fields.update(answer="partial", start_at=point.isoformat(), end_at=end.isoformat())
        elif message in ("同意", "可以", "可以，我能来", "可以来", "我能来", "好的", "yes"):
            fields["answer"] = "yes"
    if fields["answer"] == "unknown":
        client = model_client if model_client is not None else get_default_model_client()
        if client is not None:
            try:
                fields = client.interpret_candidate_reply(message, assignment)
                source = "model"
            except Exception:
                return _result({"answer": "unknown", "reason": message}, "rules_fallback")
    if not isinstance(fields, dict) or fields.get("answer") not in ("yes", "no", "partial"):
        return _result({"answer": "unknown", "reason": message}, source)
    if fields["answer"] == "partial":
        try:
            left, right = (datetime.fromisoformat(fields[key]) for key in ("start_at", "end_at"))
            if left.utcoffset() is None or right.utcoffset() is None or not start <= left < right <= end:
                raise ValueError
        except (KeyError, TypeError, ValueError):
            return _result({"answer": "unknown", "reason": "回复时段超出邀请或时间格式无效"}, source)
    normalized = {"answer": fields["answer"], "reason": str(fields.get("reason", message))[:500]}
    if fields["answer"] == "partial":
        normalized.update(start_at=left.isoformat(), end_at=right.isoformat())
    return _result(normalized, source)


def _result(fields, source):
    ok = fields.get("answer") in ("yes", "no", "partial")
    return dict(ok=ok, fields=fields, source=source,
                message="请核对回复结果，再确认执行。" if ok else "请明确回复同意、拒绝或本次邀请内的可补时段。")
