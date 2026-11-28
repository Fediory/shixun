"""Planned payroll in integer fen, with explicit baseline schedules."""

from collections import defaultdict
from datetime import timedelta

from .coverage import active_leaves, effective_shifts
from .hours import ACTIVE_SHIFT_STATUSES, as_hours, interval, merge_intervals


def payroll(rate, duration):
    if type(rate) is not int or rate < 0:
        raise ValueError('hourly_rate 必须是非负整数分/小时')
    microseconds_per_hour = 3_600_000_000
    microseconds = duration // timedelta(microseconds=1)
    return (rate * microseconds + microseconds_per_hour // 2) // microseconds_per_hour


def _summarize(shifts, rates, scope_store, scope_bounds):
    times = defaultdict(list)
    for row in shifts:
        if row['status'] not in ACTIVE_SHIFT_STATUSES:
            continue
        if scope_store is not None and row['store_id'] != scope_store:
            continue
        start, end = interval(row)
        if scope_bounds is not None:
            left, right = scope_bounds
            start, end = max(start, left), min(end, right)
        if start < end:
            times[row['employee_id']].append((start, end))
    durations = {eid: sum((end - start for start, end in merge_intervals(times[eid])), timedelta())
                 for eid in sorted(rates)}
    unknown = times.keys() - rates.keys()
    if unknown:
        raise ValueError('排班员工缺少时薪档案：%s' % ', '.join(sorted(unknown)))
    return {
        'cost': sum(payroll(rates[eid], duration) for eid, duration in durations.items() if duration),
        'hours_by_employee': {eid: as_hours(duration) for eid, duration in durations.items()},
    }, durations


def calculate_metrics(state):
    """Compare planned schedules over one optional event scope at identical rates."""
    snapshots = state['snapshots']
    if not {'original', 'after_leave'} <= snapshots.keys():
        raise ValueError('缺少 original 或 after_leave 排班快照')
    scope = snapshots.get('scope')
    scope_bounds = interval(scope) if scope is not None else None
    scope_store = scope.get('store_id') if scope is not None else None
    rates = {row['id']: row['hourly_rate'] for row in state['employees']}
    final_shifts = effective_shifts(state['shifts'], active_leaves(state))
    schedules = dict(original=snapshots['original'], after_leave=snapshots['after_leave'],
                     final=final_shifts)
    result, durations = {}, {}
    for name, shifts in schedules.items():
        result[name], durations[name] = _summarize(shifts, rates, scope_store, scope_bounds)
    result['replacement_increment'] = result['final']['cost'] - result['after_leave']['cost']
    result['change_from_original'] = result['final']['cost'] - result['original']['cost']
    for baseline, key in [('after_leave', 'replacement_hours_by_employee'),
                          ('original', 'change_from_original_hours_by_employee')]:
        result[key] = {eid: as_hours(durations['final'][eid] - durations[baseline][eid])
                       for eid in durations['final']}
    return result
