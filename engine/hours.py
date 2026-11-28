"""Natural-week accounting using half-open, timezone-aware intervals."""

import re
from datetime import datetime, time, timedelta, timezone

try:
    from zoneinfo import ZoneInfo
except ImportError:  # Python 3.7 and 3.8 support fixed offsets.
    ZoneInfo = None


ACTIVE_SHIFT_STATUSES = frozenset({'scheduled', 'confirmed', 'in_progress'})


def rule_timezone(rules):
    name = rules['timezone']
    if name == 'UTC':
        return timezone.utc
    if isinstance(name, str) and re.fullmatch(r'[+-](?:[01][0-9]|2[0-3]):[0-5][0-9]', name):
        minutes = int(name[1:3]) * 60 + int(name[4:6])
        return timezone(timedelta(minutes=minutes if name[0] == '+' else -minutes))
    if ZoneInfo is not None:
        try:
            return ZoneInfo(name)
        except KeyError:
            pass
    raise ValueError('无法加载规则时区，请配置 UTC、固定偏移或可用的 IANA 时区')


def interval(record):
    points = []
    for key in ('start_at', 'end_at'):
        raw = record[key]
        if not isinstance(raw, str):
            raise ValueError('%s 必须是带时区的 ISO 8601 时间' % key)
        value = datetime.fromisoformat(raw[:-1] + '+00:00' if raw.endswith('Z') else raw)
        if value.utcoffset() is None:
            raise ValueError('%s 必须带时区' % key)
        points.append(value.astimezone(timezone.utc))
    start, end = points
    if start >= end:
        raise ValueError('开始时间必须早于结束时间')
    return start, end


def merge_intervals(intervals):
    merged = []
    for start, end in sorted(intervals):
        if merged and start <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(end, merged[-1][1]))
        else:
            merged.append((start, end))
    return merged


def week_durations(intervals, zone):
    totals = {}
    for start, end in intervals:
        while start < end:
            local_date = start.astimezone(zone).date()
            monday = local_date - timedelta(days=local_date.weekday())
            next_week = datetime.combine(monday + timedelta(days=7), time(), zone)
            stop = min(end, next_week.astimezone(timezone.utc))
            key = monday.isoformat()
            totals[key] = totals.get(key, timedelta()) + (stop - start)
            start = stop
    return totals


def active_shifts(state, employee_id):
    return [row for row in state['shifts'] if row['employee_id'] == employee_id
            and row['status'] in ACTIVE_SHIFT_STATUSES]


def employee_week_durations(state, employee_id, zone):
    worked = merge_intervals(interval(row) for row in state['worked_time']
                             if row['employee_id'] == employee_id)
    scheduled = [interval(row) for row in active_shifts(state, employee_id)]
    completed = week_durations(worked, zone)
    # Union prevents duplicate records or an in-progress shift from counting twice.
    total = week_durations(merge_intervals(worked + scheduled), zone)
    return completed, total


def as_hours(duration):
    return duration.total_seconds() / 3600


def calculate_weekly_hours(state, employee_id):
    """Return Monday-keyed completed, scheduled and total hours for one employee."""
    completed, total = employee_week_durations(state, employee_id, rule_timezone(state['rules']))
    return {
        week: {
            'completed_hours': as_hours(completed.get(week, timedelta())),
            'scheduled_hours': as_hours(total[week] - completed.get(week, timedelta())),
            'total_hours': as_hours(total[week]),
        }
        for week in sorted(total)
    }
