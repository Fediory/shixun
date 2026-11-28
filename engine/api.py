"""Public entry points for the scheduling engine."""

import math
from collections import defaultdict
from datetime import timedelta

from .costs import calculate_metrics, payroll
from .coverage import active_leaves, detect_gaps as _detect_gaps, effective_shifts
from .hours import (
    active_shifts, as_hours, calculate_weekly_hours, employee_week_durations,
    interval, merge_intervals, rule_timezone, week_durations,
)

__all__ = ['calculate_weekly_hours', 'validate_assignment', 'detect_gaps', 'find_candidates',
           'calculate_metrics', 'solve_gaps']

EMPLOYMENT_TYPES = frozenset({'full_time', 'part_time', 'intern'})


def _violation(code, message, **evidence):
    return {'code': code, 'message': message, 'evidence': evidence}


def _result(violations):
    return {'valid': not violations, 'violations': violations}


def _overlaps(left, right):
    return left[0] < right[1] and right[0] < left[1]


def _qualification(employee, role, requirements):
    missing_skills = sorted(set(requirements.get('skills', [])) - set(employee['skills']))
    missing_certs = sorted(set(requirements.get('certifications', [])) - set(employee['certifications']))
    allowed = requirements.get('employment_types', EMPLOYMENT_TYPES)
    if missing_skills or missing_certs or employee['employment_type'] not in allowed:
        return _violation('ROLE_MISMATCH', '员工身份、技能或证书不满足岗位要求',
                          role=role, employment_type=employee['employment_type'],
                          allowed_employment_types=sorted(allowed),
                          missing_skills=missing_skills, missing_certifications=missing_certs)
    return None


def _limit_violations(state, employee, proposed):
    rules = state['rules']
    limits = rules['weekly_limits']
    employment_type = employee['employment_type']
    limit = limits.get(employment_type, limits.get('default'))
    if type(limit) not in (int, float) or not math.isfinite(limit) or limit < 0:
        raise ValueError('缺少该员工身份适用的有效周工时上限')
    zone = rule_timezone(rules)
    _, existing = employee_week_durations(state, employee['id'], zone)
    violations = []
    for week, additional in week_durations([proposed], zone).items():
        current = existing.get(week, timedelta())
        projected = current + additional
        if projected > timedelta(hours=limit):
            violations.append(_violation(
                'WEEKLY_HOURS_EXCEEDED', '补班后周工时超过模拟上限',
                week_start=week, current_hours=as_hours(current),
                additional_hours=as_hours(additional), projected_hours=as_hours(projected),
                limit_hours=limit,
            ))
    return violations


def validate_assignment(state, assignment):
    """Check a proposed additional assignment; neither input is modified."""
    try:
        proposed = interval(assignment)
        start, end = proposed
        employee_id, store_id, role = (assignment[key] for key in ('employee_id', 'store_id', 'role'))
        if not all(isinstance(value, str) and value.strip() for value in (employee_id, store_id, role)):
            raise ValueError('员工、门店和岗位必须为非空字符串')
        employee = next((row for row in state['employees'] if row['id'] == employee_id), None)
        if employee is None:
            return _result([_violation('EMPLOYEE_NOT_FOUND', '找不到员工', employee_id=employee_id)])
        if employee['employment_type'] not in EMPLOYMENT_TYPES:
            raise ValueError('员工身份无效')

        requirements = state['rules']['role_requirements']
        if role not in requirements:
            return _result([_violation('ROLE_NOT_CONFIGURED', '岗位缺少资格配置', role=role)])
        qualification = _qualification(employee, role, requirements[role])
        violations = [qualification] if qualification else []

        available = merge_intervals(interval(row) for row in employee['availability'])
        if not any(left <= start and end <= right for left, right in available):
            violations.append(_violation('OUTSIDE_AVAILABILITY', '可用时间未覆盖整段补班',
                                         start_at=assignment['start_at'], end_at=assignment['end_at']))

        for row in active_leaves(state):
            if row['employee_id'] == employee_id and _overlaps(proposed, interval(row)):
                violations.append(_violation('LEAVE_CONFLICT', '与请假时段重叠', leave_id=row.get('id')))

        for row in active_shifts(state, employee_id):
            if _overlaps(proposed, interval(row)):
                violations.append(_violation('SHIFT_CONFLICT', '与已有班次重叠',
                                             shift_id=row['id'], store_id=row['store_id']))
        for row in state['worked_time']:
            if row['employee_id'] == employee_id and _overlaps(proposed, interval(row)):
                violations.append(_violation('WORKED_TIME_CONFLICT', '与已完成工时重叠',
                                             start_at=row['start_at'], end_at=row['end_at']))

        travel = state['rules'].get('transfer_minutes', 0)
        if type(travel) not in (int, float) or not math.isfinite(travel) or travel < 0:
            raise ValueError('借调通勤分钟数必须为非负数')
        if employee['store_id'] != store_id and travel:
            travelling = (start - timedelta(minutes=travel), end + timedelta(minutes=travel))
            busy = active_shifts(state, employee_id) + [row for row in state['worked_time']
                                                       if row['employee_id'] == employee_id]
            unavailable = not any(left <= travelling[0] and travelling[1] <= right for left, right in available)
            conflict = any(_overlaps(travelling, interval(row)) for row in busy)
            leave_conflict = any(row['employee_id'] == employee_id and _overlaps(travelling, interval(row))
                                 for row in active_leaves(state))
            if unavailable or conflict or leave_conflict:
                violations.append(_violation('TRANSFER_TRAVEL_CONFLICT', '借调往返通勤与空闲时间或原班表冲突',
                                             travel_minutes=travel))

        violations.extend(_limit_violations(state, employee, proposed))
        return _result(violations)
    except (KeyError, TypeError, ValueError, OverflowError) as error:
        return _result([_violation('INVALID_INPUT', '排班输入或规则无效', detail=str(error))])


def detect_gaps(state):
    """Return uncovered demand by store, role and interval."""
    return _detect_gaps(state, _qualification)


def _effective_state(state):
    return dict(state, shifts=effective_shifts(state['shifts'], active_leaves(state)))


def _candidate_pool(state, gap):
    start, end = interval(gap)
    target = {key: gap[key] for key in ('store_id', 'role', 'start_at', 'end_at')}
    zone = rule_timezone(state['rules'])
    weeks = week_durations([(start, end)], zone)
    ranked, excluded = [], []
    for employee in state['employees']:
        eid = employee['id']
        external = employee['store_id'] != gap['store_id']
        if external and gap.get('allow_cross_store') is not True:
            excluded.append(dict(employee_id=eid, violations=[_violation(
                'OTHER_STORE', '外店员工需走借调流程', store_id=employee['store_id'])]))
            continue
        assignment = dict(target, employee_id=eid)
        checked = validate_assignment(state, assignment)
        if not checked['valid']:
            excluded.append(dict(employee_id=eid, violations=checked['violations']))
            continue
        _, durations = employee_week_durations(state, eid, zone)
        weekly = {week: as_hours(durations.get(week, timedelta())) for week in weeks}
        cost = payroll(employee['hourly_rate'], end - start)
        ranked.append(dict(employee_id=eid, assignment=assignment, cost=cost,
                           weekly_hours=sum(weekly.values()), weekly_hours_by_week=weekly,
                           requires_transfer=external))
    ranked.sort(key=lambda row: (row['cost'], row['weekly_hours'], row['employee_id']))
    return dict(candidates=ranked, excluded=excluded,
                ranking_order=['cost', 'weekly_hours', 'employee_id'])


def find_candidates(state, gap):
    """Rank eligible employees for the whole gap and explain exclusions."""
    return _candidate_pool(_effective_state(state), gap)


def solve_gaps(state, gaps):
    """Greedily propose same-store assignments; remaining gaps may still be solvable."""
    working = _effective_state(state)
    ordered = sorted(gaps, key=lambda gap: (interval(gap)[0], gap['store_id'], gap['role']))
    previous_end = {}
    for gap in ordered:
        start, end = interval(gap)
        key = gap['store_id'], gap['role']
        if type(gap['missing']) is not int or gap['missing'] < 1:
            raise ValueError('缺岗人数必须是正整数')
        if key in previous_end and start < previous_end[key]:
            raise ValueError('同一门店和岗位的缺口时段不能重叠')
        previous_end[key] = end

    proposals, unresolved = [], []
    shift_ids = {row['id'] for row in working['shifts']}
    proposal_number = 0
    for gap in ordered:
        target = dict(gap, allow_cross_store=False)
        filled = 0
        for candidate in _candidate_pool(working, target)['candidates'][:gap['missing']]:
            assignment = candidate['assignment']
            while True:
                proposal_number += 1
                shift_id = 'proposal-%d' % proposal_number
                if shift_id not in shift_ids:
                    break
            shift_ids.add(shift_id)
            working['shifts'].append(dict(assignment, id=shift_id, status='confirmed'))
            proposals.append(assignment)
            filled += 1
        if filled < gap['missing']:
            unresolved.append(dict(gap, missing=gap['missing'] - filled))
    return dict(assignments=proposals, unresolved_gaps=unresolved, strategy='greedy')
