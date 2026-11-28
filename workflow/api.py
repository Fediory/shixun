"""Leave-message parsing. DeepSeek proposes fields; code accepts only grounded ones."""

import json
import re
from datetime import datetime, timedelta

from .deepseek import DeepSeekClient, ModelUnavailable

_PARSE_SYSTEM = (
    '你是咖啡店排班系统的请假解析器。只根据用户消息和给定的 today、员工名单抽取字段，'
    '不能补充消息里没有的员工、日期或时间。无法确定时填 null。'
    '今天、明天、后天、下周等相对日期必须按 today 换算成 YYYY-MM-DD，不要使用你自己的当前日期。'
    '小时使用 0 到 24 的整数；消息里出现“半”或非零分钟时，start_hour 和 end_hour 都填 null。'
    'reason 只能摘录消息中的原因。只输出一个 JSON 对象，字段为 '
    'employee_id、employee_name、date、start_hour、end_hour、reason。'
)
_DRAFT_SYSTEM = (
    '你是咖啡店排班助手。根据给定事实写一条简短中文邀请，请 candidate_name 补班。'
    '不要更换人选、日期或时间，不要新增事实。只输出 JSON：{"text":"..."}。'
)
_MANUAL = '也可以直接执行：python app.py leave <员工ID> <日期> <开始小时> <结束小时>'
_CN = {'零': 0, '一': 1, '二': 2, '两': 2, '三': 3, '四': 4, '五': 5,
       '六': 6, '七': 7, '八': 8, '九': 9}


def parse_leave_message(message, context, client=None):
    """Extract a leave request. Missing or unverifiable fields become questions.

    The model never supplies an employee who is not named in the message.
    Explicit dates and hour ranges in the text override the model.
    """
    if not isinstance(message, str) or not message.strip():
        return _envelope('NEEDS_INPUT', '请提供请假消息。', ['请补充员工姓名、日期和整点时段。', _MANUAL],
                         _fields(None, None, None, None, None, None), ['employee', 'date', 'time'], 'rules')
    text = message.strip()
    employees = _employees(context if isinstance(context, dict) else {})
    today = _today(context if isinstance(context, dict) else {})
    model_data, model_error = _ask_model(text, employees, today, client)
    resolved = _resolve(text, employees, today, model_data)
    if not resolved['missing']:
        warning = None
        if model_error and '未配置 DEEPSEEK_API_KEY' not in str(model_error):
            warning = 'DeepSeek 调用失败，已改用有限格式解析：%s' % model_error
        return _envelope('OK', '请假信息已解析，提交前请核对员工、日期和时间。', [],
                         resolved['fields'], [], 'model' if model_data is not None else 'rules', warning)
    questions = _questions(resolved['missing'])
    if model_error:
        notice = '未配置 DEEPSEEK_API_KEY，无法解析这段自然语言。' if '未配置 DEEPSEEK_API_KEY' in str(model_error) \
            else 'DeepSeek 暂不可用：%s。' % model_error
        return _envelope('MODEL_UNAVAILABLE', notice + '请补充完整信息，或改用结构化命令。',
                         questions, resolved['fields'], resolved['missing'], 'rules')
    return _envelope('NEEDS_INPUT', '请假信息不完整，请补充后再提交。',
                     questions, resolved['fields'], resolved['missing'], 'model')


def draft_invitation(context, client=None):
    """Write a candidate invitation. Unusable model output falls back to a fixed template."""
    fallback = _invitation_template(context)
    try:
        raw = (client or DeepSeekClient()).complete([
            {'role': 'system', 'content': _DRAFT_SYSTEM},
            {'role': 'user', 'content': json.dumps(context, ensure_ascii=False)},
        ])
        data = _extract_json(raw)
        text = data.get('text') if isinstance(data, dict) else None
        candidate = str(context.get('candidate_name') or '')
        date = str(context.get('date') or '')
        if isinstance(text, str) and candidate and candidate in text and date and date in text:
            return text.strip()
    except (ModelUnavailable, ValueError, TypeError):
        pass
    return fallback


def _ask_model(message, employees, today, client):
    payload = {
        'today': today,
        'employees': employees,
        'message': message[:4000],
    }
    try:
        raw = (client or DeepSeekClient()).complete([
            {'role': 'system', 'content': _PARSE_SYSTEM},
            {'role': 'user', 'content': json.dumps(payload, ensure_ascii=False)},
        ])
        data = _extract_json(raw)
        if not isinstance(data, dict):
            raise ValueError('模型输出不是 JSON 对象')
        return data, None
    except (ModelUnavailable, ValueError) as exc:
        return None, exc


def _resolve(message, employees, today, model_data):
    employee_id, employee_missing = _resolve_employee(message, employees)
    date, date_missing = _resolve_date(message, today, (model_data or {}).get('date'))
    start, end, time_missing = _resolve_hours(message, model_data)
    name = next((row['name'] for row in employees if row['id'] == employee_id), None)
    reason = _reason(message, (model_data or {}).get('reason'))
    missing = [item for item in (employee_missing, date_missing, time_missing) if item]
    return {'fields': _fields(employee_id, name, date, start, end, reason), 'missing': missing}


def _resolve_employee(message, employees):
    remaining = message
    found = []
    for row in sorted(employees, key=lambda item: len(item['name']), reverse=True):
        if row['name'] in remaining:
            found.append(row['id'])
            remaining = remaining.replace(row['name'], ' ' * len(row['name']))
    for match in re.finditer(r'(?<![A-Za-z0-9])E\d+', message):
        if any(row['id'] == match.group() for row in employees) and match.group() not in found:
            found.append(match.group())
    if len(found) == 1:
        return found[0], None
    return None, 'employee'


def _resolve_date(message, today, model_date):
    iso = [item for item in re.findall(r'\d{4}-\d{2}-\d{2}', message) if _valid_day(item)]
    relative = _relative_words(message)
    month_days = _month_days(message, today)
    if len(iso) > 1 or len(relative) > 1 or len(month_days) > 1:
        return None, 'date'
    signals = []
    if len(iso) == 1:
        signals.append(iso[0])
    if len(relative) == 1:
        if not today:
            return None, 'date'
        signals.append(_shift(today, relative[0]))
    if len(month_days) == 1:
        signals.append(month_days[0])
    unique = []
    for item in signals:
        if item not in unique:
            unique.append(item)
    if len(unique) > 1:
        return None, 'date'
    if len(unique) == 1:
        return unique[0], None
    if today and _valid_day(model_date) and re.search(r'下周|这周|本周|周[一二三四五六日天]|星期[一二三四五六日天]', message):
        return model_date, None
    return None, 'date'


def _resolve_hours(message, model_data):
    if re.search(r'点半|时半', message) or any(item != '00' for item in re.findall(r':(\d{2})', message)):
        return None, None, 'time_fraction'
    ranges = _hour_ranges(message)
    unique = []
    for item in ranges:
        if item not in unique:
            unique.append(item)
    if len(unique) > 1:
        return None, None, 'time'
    if len(unique) == 1:
        start, end = unique[0]
        if _valid_span(start, end):
            return start, end, None
        return None, None, 'time'
    if _has_time_cue(message):
        start = _as_hour(None if model_data is None else model_data.get('start_hour'))
        end = _as_hour(None if model_data is None else model_data.get('end_hour'))
        if _valid_span(start, end):
            return start, end, None
    return None, None, 'time'


def _hour_ranges(message):
    text = re.sub(r'\d{4}-\d{2}-\d{2}', ' ', message)
    text = re.sub(r'\d{1,2}\s*月\s*\d{1,2}\s*日?', ' ', text)
    pattern = re.compile(
        r'([零一二两三四五六七八九十\d]{1,3})\s*(?:点|:00)?\s*(?:到|至|—|-|~)\s*'
        r'([零一二两三四五六七八九十\d]{1,3})\s*(?:点|:00)?')
    found = []
    for left, right in pattern.findall(text):
        start, end = _cn_number(left), _cn_number(right)
        if start is not None and end is not None:
            found.append((start, end))
    return found


def _reason(message, value):
    if not isinstance(value, str):
        return None
    reason = value.strip()
    if not reason or len(reason) > 80 or reason not in message:
        return None
    return reason


def _employees(context):
    rows = context.get('employees')
    if not isinstance(rows, list):
        return []
    result = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        employee_id, name = row.get('id'), row.get('name')
        if isinstance(employee_id, str) and employee_id.strip() and isinstance(name, str) and name.strip():
            result.append({'id': employee_id.strip(), 'name': name.strip()})
    return result


def _today(context):
    value = context.get('today')
    if isinstance(value, str) and _valid_day(value):
        return value
    return None


def _relative_words(message):
    remaining = message
    found = []
    for word in ('大后天', '后天', '明天', '今天'):
        if word in remaining:
            found.append(word)
            remaining = remaining.replace(word, ' ' * len(word))
    return found


def _shift(today, word):
    offset = {'今天': 0, '明天': 1, '后天': 2, '大后天': 3}[word]
    return (datetime.strptime(today, '%Y-%m-%d') + timedelta(days=offset)).strftime('%Y-%m-%d')


def _month_days(message, today):
    if not today:
        return []
    year = int(today[:4])
    found = []
    for month, day in re.findall(r'(\d{1,2})\s*月\s*(\d{1,2})\s*日?', message):
        candidate = '%04d-%02d-%02d' % (year, int(month), int(day))
        if _valid_day(candidate):
            found.append(candidate)
    return found


def _valid_day(value):
    if not isinstance(value, str) or not re.fullmatch(r'\d{4}-\d{2}-\d{2}', value):
        return False
    try:
        datetime.strptime(value, '%Y-%m-%d')
    except ValueError:
        return False
    return True


def _cn_number(text):
    if text.isdigit():
        return int(text)
    if text == '十':
        return 10
    if len(text) == 2 and text[0] == '十' and text[1] in _CN:
        return 10 + _CN[text[1]]
    if len(text) == 2 and text[1] == '十' and text[0] in _CN:
        return _CN[text[0]] * 10
    if len(text) == 3 and text[1] == '十' and text[0] in _CN and text[2] in _CN:
        return _CN[text[0]] * 10 + _CN[text[2]]
    if len(text) == 1 and text in _CN:
        return _CN[text]
    return None


def _as_hour(value):
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, int):
        hour = value
    elif isinstance(value, float) and value.is_integer():
        hour = int(value)
    elif isinstance(value, str) and re.fullmatch(r'\d{1,2}', value.strip()):
        hour = int(value.strip())
    else:
        return None
    if 0 <= hour <= 24:
        return hour
    return None


def _valid_span(start, end):
    return start is not None and end is not None and 0 <= start < end <= 24


def _has_time_cue(message):
    return re.search(r'\d{1,2}\s*[:点时]|[零一二两三四五六七八九十]{1,3}\s*点', message) is not None


def _questions(missing):
    questions = []
    if 'employee' in missing:
        questions.append('请补充唯一员工姓名。')
    if 'date' in missing:
        questions.append('请补充明确的请假日期。')
    if 'time' in missing:
        questions.append('请补充整点开始和结束时间，例如 7到11点。')
    if 'time_fraction' in missing:
        questions.append('当前演示只接受整点小时，请改用结构化命令说明时间。')
    questions.append(_MANUAL)
    return questions


def _fields(employee_id, name, date, start, end, reason):
    return {
        'employee_id': employee_id, 'employee_name': name, 'date': date,
        'start_hour': start, 'end_hour': end, 'reason': reason,
    }


def _envelope(code, message, questions, fields, missing, source, warning=None):
    return {
        'ok': code == 'OK', 'code': code, 'message': message, 'questions': questions,
        'fields': fields, 'missing': missing, 'source': source, 'warning': warning,
    }


def _invitation_template(context):
    reason = context.get('reason') or ''
    reason_text = '原因是%s。' % reason if reason else ''
    return '%s你好，%s于%s %s点至%s点无法上%s班次。%s想请你补位，是否可以？' % (
        context.get('candidate_name') or '', context.get('absent_name') or '',
        context.get('date') or '', context.get('start_hour'), context.get('end_hour'),
        context.get('role') or '原', reason_text)


def _extract_json(text):
    if not isinstance(text, str):
        raise ValueError('模型输出不是文本')
    stripped = text.strip()
    stripped = re.sub(r'^```(?:json)?\s*', '', stripped)
    stripped = re.sub(r'\s*```$', '', stripped)
    try:
        return json.loads(stripped)
    except json.JSONDecodeError:
        start, end = stripped.find('{'), stripped.rfind('}')
        if start >= 0 and end > start:
            return json.loads(stripped[start:end + 1])
        raise ValueError('模型输出不是 JSON')
