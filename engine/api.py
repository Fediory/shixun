"""Public entry points for the scheduling engine."""

import math
from datetime import timedelta

from .hours import (
    active_shifts, as_hours, calculate_weekly_hours, employee_week_durations,
    interval, merge_intervals, rule_timezone, week_durations,
)

__all__ = ['calculate_weekly_hours', 'validate_assignment']

EMPLOYMENT_TYPES = frozenset({'full_time', 'part_time', 'intern'})
INACTIVE_LEAVE_STATUSES = frozenset({'withdrawn', 'cancelled', 'rejected'})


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

        for row in state['leaves']:
            if (row['employee_id'] == employee_id and row.get('status') not in INACTIVE_LEAVE_STATUSES
                    and _overlaps(proposed, interval(row))):
                violations.append(_violation('LEAVE_CONFLICT', '与请假时段重叠', leave_id=row.get('id')))

        for row in active_shifts(state, employee_id):
            if _overlaps(proposed, interval(row)):
                violations.append(_violation('SHIFT_CONFLICT', '与已有班次重叠',
                                             shift_id=row['id'], store_id=row['store_id']))
        for row in state['worked_time']:
            if row['employee_id'] == employee_id and _overlaps(proposed, interval(row)):
                violations.append(_violation('WORKED_TIME_CONFLICT', '与已完成工时重叠',
                                             start_at=row['start_at'], end_at=row['end_at']))

        violations.extend(_limit_violations(state, employee, proposed))
        return _result(violations)
    except (KeyError, TypeError, ValueError, OverflowError) as error:
        return _result([_violation('INVALID_INPUT', '排班输入或规则无效', detail=str(error))])
