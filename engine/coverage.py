"""Effective shifts and coverage by time segment."""

from collections import defaultdict

from .hours import ACTIVE_SHIFT_STATUSES, interval, merge_intervals, rule_timezone


def active_leaves(state):
    inactive = {'withdrawn', 'cancelled', 'rejected'}
    return [row for row in state['leaves'] if row.get('status') not in inactive]


def effective_shifts(shifts, leaves):
    """Return active shift fragments with overlapping leave removed."""
    by_employee = defaultdict(list)
    for row in leaves:
        by_employee[row['employee_id']].append(interval(row))
    for employee in by_employee:
        by_employee[employee] = merge_intervals(by_employee[employee])

    result = []
    for row in shifts:
        if row['status'] not in ACTIVE_SHIFT_STATUSES:
            continue
        start, end = interval(row)
        cursor = start
        for left, right in by_employee[row['employee_id']]:
            if left >= end:
                break
            if right <= cursor:
                continue
            if cursor < left:
                result.append(dict(row, start_at=cursor.isoformat(), end_at=left.isoformat()))
            cursor = max(cursor, right)
        if cursor < end:
            # Preserve the source record's offsets on unaffected fragments.
            start_at = row['start_at'] if cursor == start else cursor.isoformat()
            result.append(dict(row, start_at=start_at))
    return result


def _assign_slots(required, available):
    """Match employees to slots, reassigning where it increases total coverage."""
    slots = [(key, index) for key in sorted(required) for index in range(required[key])]
    assigned = {}

    def match(slot, visited):
        for employee in sorted(available[slot[0]]):
            if employee not in visited:
                visited.add(employee)
                if employee not in assigned or match(assigned[employee], visited):
                    assigned[employee] = slot
                    return True
        return False

    missing = defaultdict(int)
    for slot in slots:
        if not match(slot, set()):
            missing[slot[0]] += 1
    return missing


def detect_gaps(state, qualifies):
    rules = state['rules']
    windows = [(row, *interval(row)) for row in rules['coverage_requirements']]
    if not windows:
        return []
    roles = rules['role_requirements']
    employees = {row['id']: row for row in state['employees']}
    shifts = []
    needed = set()
    for row, _, _ in windows:
        for role, count in row['required'].items():
            if role not in roles or type(count) is not int or count < 0:
                raise ValueError('岗位需求须使用已配置岗位和非负整数人数')
            needed.add((row['store_id'], role))
    first = min(start for _, start, _ in windows)
    last = max(end for _, _, end in windows)
    for shift in effective_shifts(state['shifts'], active_leaves(state)):
        key = shift['store_id'], shift['role']
        if key in needed and qualifies(employees[shift['employee_id']], key[1], roles[key[1]]) is None:
            start, end = interval(shift)
            if start < last and first < end:
                shifts.append((key, shift['employee_id'], max(start, first), min(end, last)))

    bounds = {point for _, start, end in windows for point in (start, end)}
    bounds.update(point for _, _, start, end in shifts for point in (start, end))
    bounds = sorted(bounds)
    zone = rule_timezone(rules)
    gaps_by_role = defaultdict(list)
    for start, end in zip(bounds, bounds[1:]):
        required = defaultdict(int)
        for row, left, right in windows:
            if left <= start and end <= right:
                for role, count in row['required'].items():
                    key = row['store_id'], role
                    required[key] = max(required[key], count)
        if not required:
            continue
        available = defaultdict(set)
        for key, employee, left, right in shifts:
            if left <= start and end <= right:
                available[key].add(employee)
        for (store, role), missing in _assign_slots(required, available).items():
            gaps = gaps_by_role[store, role]
            start_at, end_at = (point.astimezone(zone).isoformat() for point in (start, end))
            if gaps and gaps[-1]['end_at'] == start_at and gaps[-1]['missing'] == missing:
                gaps[-1]['end_at'] = end_at
            else:
                gaps.append(dict(store_id=store, role=role, start_at=start_at, end_at=end_at,
                                 missing=missing))
    return sorted((gap for gaps in gaps_by_role.values() for gap in gaps),
                  key=lambda gap: (interval(gap)[0], gap['store_id'], gap['role']))
