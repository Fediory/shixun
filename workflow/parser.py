"""Deterministic leave-event parser with optional model fallback.

The parser accepts either a structured mapping or a small Chinese natural
language format.  It never writes state or calls the real model service.  A
caller may inject ``context['model_client']`` for a future model integration;
the returned model data is validated by the same deterministic checks.
"""

import re
from datetime import date, datetime, timedelta
from copy import deepcopy

from .contracts import INVALID_INPUT, MODEL_UNAVAILABLE, NEEDS_INPUT, OK, parse_result
from .llm_client import get_default_model_client


REQUIRED_FIELDS = ("employee_id", "date", "start", "end")
FIELD_QUESTIONS = {
    "employee_id": "请补充员工姓名或员工 ID。",
    "date": "请补充请假日期，例如 2026-11-29，或说明“明天”。",
    "start": "请补充请假开始时间，例如 7 点。",
    "end": "请补充请假结束时间，例如 11 点。",
}

DEFAULT_TODAY = date.today().isoformat()


def parse_leave_message(message, context=None):
    """Parse a leave request into validated fields and follow-up questions.

    ``context`` may contain ``employees``/``employee_directory`` and a date
    value under ``today``, ``current_date`` or ``now``.  It may also contain a
    callable ``model_client`` for fallback parsing.
    """

    context = dict(context or {})
    source_message = message.get("source_message", "") if isinstance(message, dict) else message

    if isinstance(message, dict):
        parsed, errors = _from_mapping(message, context)
    elif isinstance(message, str):
        parsed, errors = _from_text(message, context)
    else:
        return parse_result(
            False,
            INVALID_INPUT,
            "请假输入必须是文本或结构化对象。",
            missing=list(REQUIRED_FIELDS),
            questions=["请提供员工、日期和时间范围。"],
            source_message=source_message,
        )

    if not errors and _missing_required(parsed) and isinstance(message, str):
        model_result = _try_model_fallback(message, context)
        if model_result is not None:
            model_fields, errors = _normalise_model_result(model_result, context)
            if not errors:
                merged = dict(parsed)
                merged.update(model_fields)
                parsed = merged
                errors = _validate_fields(parsed)

    if errors:
        return parse_result(
            False,
            INVALID_INPUT,
            errors[0],
            fields=parsed,
            missing=[],
            questions=[],
            errors=errors,
            source_message=source_message,
        )

    missing = _missing_required(parsed)
    if missing:
        model_client = _configured_model_client(context)
        if model_client is not None and context.get("model_required") and isinstance(message, str):
            return parse_result(
                False,
                MODEL_UNAVAILABLE,
                "模型解析不可用，请使用结构化输入继续。",
                fields=parsed,
                missing=missing,
                questions=_questions_for(missing),
                source_message=source_message,
            )
        fallback_extra = {"model_failed": True} if context.get("_model_failed") else {}
        return parse_result(
            False,
            NEEDS_INPUT,
            "请补充请假所需的字段。",
            fields=parsed,
            missing=missing,
            questions=_questions_for(missing),
            source_message=source_message,
            **fallback_extra
        )

    parsed["source_message"] = source_message if source_message is not None else ""
    return parse_result(True, OK, "请假信息解析成功。", fields=parsed, source_message=source_message)


def _from_mapping(payload, context):
    """Normalise a structured payload and return ``(fields, errors)``."""

    nested = payload.get("fields") if isinstance(payload.get("fields"), dict) else payload
    fields = {}
    employee_id_value = _first(nested, "employee_id")
    employee_value = employee_id_value or _first(nested, "employee", "employee_name", "name")
    if employee_value is not None:
        if employee_id_value is not None and not _employees(context):
            employee_id, employee_error = str(employee_id_value).strip(), None
        else:
            employee_id, employee_error = _resolve_employee(employee_value, context)
        if employee_error:
            return {}, [employee_error]
        fields["employee_id"] = employee_id

    date_value = _first(nested, "date", "day", "start_date")
    if date_value is None and nested.get("start_at"):
        date_value = str(nested["start_at"])[:10]
    if date_value is not None:
        parsed_date, date_error = _parse_date(date_value, context)
        if date_error:
            return fields, [date_error]
        fields["date"] = parsed_date

    start_value = _first(nested, "start", "start_time", "start_at")
    end_value = _first(nested, "end", "end_time", "end_at")
    if context.get("allow_minutes") and nested.get("start_at") and nested.get("end_at"):
        try:
            start, end = (datetime.fromisoformat(str(nested[key]).replace("Z", "+00:00"))
                          for key in ("start_at", "end_at"))
            if start.utcoffset() is None or end.utcoffset() is None or start >= end:
                raise ValueError
        except ValueError:
            return fields, ["开始和结束时间必须带时区，且结束晚于开始。"]
        fields.update(start_at=start.isoformat(), end_at=end.isoformat(),
                      start=start.hour + start.minute / 60, end=end.hour + end.minute / 60)
        start_value = end_value = None
    if start_value is not None:
        start, start_error = _parse_hour(start_value, context.get("allow_minutes", False))
        if start_error:
            return fields, [start_error]
        fields["start"] = start
    if end_value is not None:
        end, end_error = _parse_hour(end_value, context.get("allow_minutes", False))
        if end_error:
            return fields, [end_error]
        fields["end"] = end

    reason = _first(nested, "reason", "leave_reason")
    if reason is not None:
        if not isinstance(reason, str):
            return fields, ["请假原因必须是文本。"]
        fields["reason"] = reason.strip()

    role = _first(nested, "role", "position")
    if role is not None:
        fields["role"] = str(role).strip()

    errors = _validate_fields(fields)
    return fields, errors


def _from_text(text, context):
    fields = {}
    errors = []
    employees = _employees(context)

    employee_id, employee_error = _employee_from_text(text, employees)
    if employee_error:
        errors.append(employee_error)
    elif employee_id:
        fields["employee_id"] = employee_id

    parsed_date, date_error = _date_from_text(text, context)
    if date_error:
        errors.append(date_error)
    elif parsed_date:
        fields["date"] = parsed_date

    times = _time_from_text(text, context.get("allow_minutes", False))
    if times is None:
        if _looks_like_time_range(text):
            errors.append("时间范围格式无效，请使用 7点到11点 或 07:00-11:00。")
    else:
        fields["start"], fields["end"] = times

    reason = _reason_from_text(text)
    if reason:
        fields["reason"] = reason

    if errors:
        return fields, errors
    return fields, _validate_fields(fields)


def _normalise_model_result(model_result, context):
    if not isinstance(model_result, dict):
        return {}, ["模型返回的请假结果不是结构化对象。"]
    payload = model_result.get("fields", model_result)
    if not isinstance(payload, dict):
        return {}, ["模型返回的字段不是结构化对象。"]
    return _from_mapping(payload, context)


def _try_model_fallback(message, context):
    client = _configured_model_client(context)
    if client is None:
        return None
    try:
        if callable(client):
            return client(message, deepcopy(context))
        method = getattr(client, "parse_leave_message", None) or getattr(client, "parse", None)
        if not callable(method):
            return None
        return method(message, deepcopy(context))
    except (TimeoutError, RuntimeError, OSError):
        context["_model_failed"] = True
        return None
    except Exception:
        # The model is advisory.  Parsing must remain safe when an SDK raises
        # an implementation-specific exception.
        context["_model_failed"] = True
        return None


def _configured_model_client(context):
    if context.get("disable_model"):
        return None
    client = context.get("model_client") or context.get("model_parser")
    if client is not None:
        return client
    if "_default_model_client" not in context:
        context["_default_model_client"] = get_default_model_client()
    return context["_default_model_client"]


def _first(mapping, *keys):
    for key in keys:
        if key in mapping and mapping[key] not in (None, ""):
            return mapping[key]
    return None


def _employees(context):
    raw = context.get("employees", context.get("employee_directory", []))
    if isinstance(raw, dict):
        result = []
        for employee_id, value in raw.items():
            if isinstance(value, dict):
                item = dict(value)
                item.setdefault("id", employee_id)
            else:
                item = {"id": employee_id, "name": str(value)}
            result.append(item)
        return result
    return [dict(item) for item in raw if isinstance(item, dict)]


def _resolve_employee(value, context):
    employees = _employees(context)
    token = str(value).strip()
    by_id = [e for e in employees if str(e.get("id", "")).strip().lower() == token.lower()]
    by_name = [e for e in employees if str(e.get("name", "")).strip() == token]
    matches = by_id or by_name
    if len(matches) == 1:
        return matches[0].get("id"), None
    if len(matches) > 1:
        return None, "员工姓名对应多个员工，请改用员工 ID。"
    return None, "找不到员工 %s，请补充有效姓名或员工 ID。" % token


def _employee_from_text(text, employees):
    ids = []
    for employee in employees:
        employee_id = str(employee.get("id", "")).strip()
        if employee_id and re.search(r"(?<![A-Za-z0-9])%s(?![A-Za-z0-9])" % re.escape(employee_id), text, re.I):
            ids.append(employee_id)
    names = []
    for employee in employees:
        name = str(employee.get("name", "")).strip()
        if name and name in text:
            names.append(employee)
    unique_ids = list(dict.fromkeys(ids))
    if not employees:
        unique_ids.extend(re.findall(r"(?<![A-Za-z0-9])E\d+(?![A-Za-z0-9])", text, re.I))
    name_ids = list(dict.fromkeys(str(e.get("id")) for e in names if e.get("id") is not None))
    combined = list(dict.fromkeys(unique_ids + name_ids))
    if len(combined) > 1:
        return None, "检测到多个员工，请只指定一名员工。"
    if len(combined) == 1:
        return combined[0], None
    return None, None


def _date_from_text(text, context):
    explicit = re.search(r"(?<!\d)(\d{4})[-年](\d{1,2})[-月](\d{1,2})日?", text)
    if explicit:
        return _parse_date("%04d-%02d-%02d" % tuple(map(int, explicit.groups())), context)
    for word, offset in (("今天", 0), ("明天", 1), ("后天", 2)):
        if word in text:
            base = _context_date(context)
            return (base + timedelta(days=offset)).isoformat(), None
    return None, None


def _parse_date(value, context):
    if isinstance(value, datetime):
        return value.date().isoformat(), None
    if isinstance(value, date):
        return value.isoformat(), None
    text = str(value).strip()
    if "T" in text or " " in text:
        try:
            return datetime.fromisoformat(text.replace("Z", "+00:00")).date().isoformat(), None
        except ValueError:
            pass
    if text in ("今天", "明天", "后天"):
        offsets = {"今天": 0, "明天": 1, "后天": 2}
        return (_context_date(context) + timedelta(days=offsets[text])).isoformat(), None
    match = re.match(r"^(\d{4})[-年](\d{1,2})[-月](\d{1,2})日?$", text)
    if not match:
        return None, "日期格式无效，请使用 YYYY-MM-DD。"
    try:
        return date(*map(int, match.groups())).isoformat(), None
    except ValueError:
        return None, "日期不存在，请检查月份和日期。"


def _context_date(context):
    value = context.get("today", context.get("current_date", context.get("now", DEFAULT_TODAY)))
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    text = str(value).strip()
    try:
        return datetime.fromisoformat(text.replace("Z", "+00:00")).date()
    except (ValueError, TypeError):
        return date.today()


def _time_from_text(text, allow_minutes=False):
    # Remove calendar dates before looking for ``start-end``.  Otherwise a
    # date such as ``2026-11-30`` is itself indistinguishable from a short
    # time range to the generic hyphenated-range expression.
    cleaned = re.sub(
        r"(?<!\d)\d{4}[-年]\d{1,2}[-月]\d{1,2}日?",
        " ",
        text,
    )
    pattern = re.compile(
        r"(?<!\d)(\d{1,2})(?::(\d{2}))?\s*(?:点|时)?\s*"
        r"(?:到|至|[-~～—–])\s*(\d{1,2})(?::(\d{2}))?\s*(?:点|时)?"
    )
    if allow_minutes:
        chinese = dict(zip("零一二三四五六七八九", range(10)))
        chinese["两"] = 2

        def chinese_hour(match):
            hour = match[1]
            tens, mark, units = hour.partition("十")
            value = 10 * chinese.get(tens, 1) + chinese.get(units, 0) if mark else chinese[hour]
            return str(value) + match[2]

        cleaned = re.sub(r"([零一二两三四五六七八九]?十[一二三四五六七八九]?|[零一二两三四五六七八九])(点|时)",
                         chinese_hour, cleaned)
        cleaned = re.sub(r"([0-9]{1,2})\s*(?:点|时)\s*(半|[0-9]{1,2}分)",
                         lambda m: "%s:%02d" % (m[1], 30 if m[2] == "半" else int(m[2][:-1])), cleaned)
    match = pattern.search(cleaned)
    if not match:
        return None
    start_hour, start_minute, end_hour, end_minute = match.groups()
    start, start_error = _parse_hour(start_hour + ":" + (start_minute or "00"), allow_minutes)
    end, end_error = _parse_hour(end_hour + ":" + (end_minute or "00"), allow_minutes)
    return None if start_error or end_error else (start, end)


def _looks_like_time_range(text):
    return bool(re.search(r"\d{1,2}\s*(?:点|时|:|到|至|[-~～—–])", text))


def _parse_hour(value, allow_minutes=False):
    if allow_minutes:
        if type(value) in (int, float) and 0 <= value <= 24:
            return value, None
        match = re.fullmatch(r"(?:\d{4}-\d{2}-\d{2}T)?(\d{1,2})(?::([0-5]\d))?(?::00)?(?:[+-]\d{2}:\d{2}|Z)?(?:点|时)?", str(value).strip())
        if match:
            hours = int(match[1]) + int(match[2] or 0) / 60
            if hours <= 24:
                return hours, None
        return None, "请使用 00:00 到 24:00 之间的有效时间。"
    if isinstance(value, bool):
        return None, "时间必须是 0 到 24 点之间的整点。"
    if isinstance(value, (int, float)):
        if int(value) != value:
            return None, "时间必须是整点。"
        hour = int(value)
    else:
        text = str(value).strip()
        iso_time = re.search(r"(?:T|\s)(\d{1,2}):(\d{2})", text)
        if iso_time:
            hour, minute = int(iso_time.group(1)), iso_time.group(2)
            if minute != "00":
                return None, "当前演示只支持整点时间。"
            if not 0 <= hour <= 24:
                return None, "时间必须在 0 到 24 点之间。"
            return hour, None
        match = re.match(r"^(\d{1,2})(?::(\d{2}))?(?:点|时)?$", text)
        if not match:
            return None, "时间格式无效，请使用整点小时。"
        hour, minute = int(match.group(1)), match.group(2)
        if minute not in (None, "00"):
            return None, "当前演示只支持整点时间。"
    if not 0 <= hour <= 24:
        return None, "时间必须在 0 到 24 点之间。"
    return hour, None


def _validate_fields(fields):
    errors = []
    if "start_at" not in fields and "start" in fields and "end" in fields:
        if fields["start"] >= fields["end"]:
            errors.append("结束时间必须晚于开始时间。")
    for key in ("start", "end"):
        if key in fields and not 0 <= fields[key] <= 24:
            errors.append("时间必须在 0 到 24 点之间。")
    return errors


def _missing_required(fields):
    return [field for field in REQUIRED_FIELDS if field not in fields]


def _questions_for(missing):
    return [FIELD_QUESTIONS[field] for field in missing if field in FIELD_QUESTIONS]


def _reason_from_text(text):
    match = re.search(r"(?:原因|因为|由于)\s*[:：]?\s*(.+)$", text)
    if match:
        return match.group(1).strip(" ，,。；;。")
    return ""
