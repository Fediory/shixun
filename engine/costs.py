"""Planned payroll in integer fen, with explicit baseline schedules."""

from collections import defaultdict
from datetime import timedelta
from decimal import Decimal, ROUND_HALF_UP

from .coverage import active_leaves, effective_shifts
from .hours import ACTIVE_SHIFT_STATUSES, as_hours, interval, merge_intervals


def payroll(rate, duration):
    if type(rate) is not int or rate < 0:
        raise ValueError('hourly_rate 必须是非负整数分/小时')
    microseconds_per_hour = 3_600_000_000
    microseconds = duration // timedelta(microseconds=1)
    return (rate * microseconds + microseconds_per_hour // 2) // microseconds_per_hour


def cover_multiplier(state):
    return state.get('rules', {}).get('cost_rules', {}).get('cover_multiplier', 1)


def shift_multiplier(row, default_cover=1):
    fallback = default_cover if str(row.get('id', '')).startswith(('replacement-', 'transfer-')) else 1
    value = Decimal(str(row.get('pay_multiplier', fallback)))
    if not value.is_finite() or value < 1:
        raise ValueError('补班工资倍率必须不小于1')
    return value


def cover_payroll(rate, duration, multiplier):
    micros = duration // timedelta(microseconds=1)
    return payroll(rate, duration) + int((Decimal(rate) * (Decimal(str(multiplier)) - 1) * micros / 3_600_000_000).quantize(
        Decimal('1'), rounding=ROUND_HALF_UP))


def _summarize(shifts, rates, scope_store=None, scope_bounds=None, default_cover=1):
    times = defaultdict(list)
    premiums = defaultdict(list)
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
            premiums[row['employee_id']].append((start, end, shift_multiplier(row, default_cover)))
    durations = {eid: sum((end - start for start, end in merge_intervals(times[eid])), timedelta())
                 for eid in sorted(rates)}
    unknown = times.keys() - rates.keys()
    if unknown:
        raise ValueError('排班员工缺少时薪档案：%s' % ', '.join(sorted(unknown)))
    costs, subsidies, cover_hours = {}, {}, {}
    for eid, duration in durations.items():
        spans = premiums[eid]
        points = sorted({point for left, right, factor in spans for point in (left, right)})
        extra = Decimal(0)
        covered = timedelta()
        for left, right in zip(points, points[1:]):
            factor = max((factor for a, b, factor in spans if a <= left and right <= b), default=Decimal(1))
            if factor > 1:
                covered += right - left
                extra += Decimal(rates[eid]) * (factor - 1) * ((right - left) // timedelta(microseconds=1)) / 3_600_000_000
        subsidies[eid] = int(extra.quantize(Decimal('1'), rounding=ROUND_HALF_UP))
        costs[eid] = payroll(rates[eid], duration) + subsidies[eid]
        cover_hours[eid] = as_hours(covered)
    return {
        'cost': sum(costs.values()),
        'hours_by_employee': {eid: as_hours(duration) for eid, duration in durations.items()},
        'cost_by_employee': costs,
        'subsidy_by_employee': subsidies,
        'cover_hours_by_employee': cover_hours,
    }, durations


def schedule_payroll(shifts, rates):
    """Shared calculation for daily and weekly UI totals using saved shift rates."""
    return _summarize(shifts, rates)[0]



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
        result[name], durations[name] = _summarize(shifts, rates, scope_store, scope_bounds, cover_multiplier(state))
    result['replacement_increment'] = result['final']['cost'] - result['after_leave']['cost']
    result['change_from_original'] = result['final']['cost'] - result['original']['cost']
    for baseline, key in [('after_leave', 'replacement_hours_by_employee'),
                          ('original', 'change_from_original_hours_by_employee')]:
        result[key] = {eid: as_hours(durations['final'][eid] - durations[baseline][eid])
                       for eid in durations['final']}
    return result
