"""Independent mock data for engine development and integration examples."""

from .coverage import effective_shifts
from .scenarios import make_store_scenario


DEMO_EMPLOYEE_COUNT = 400


def _additional_people(first_number):
    profiles = (
        ('full_time', ('coffee', 'service'), ('senior_barista',), 3200),
        ('full_time', ('coffee',), (), 2600),
        ('part_time', ('service',), (), 2100),
        ('intern', ('coffee', 'service'), (), 1600),
    )
    for number in range(first_number, DEMO_EMPLOYEE_COUNT + 1):
        offset = number - first_number
        kind, skills, certifications, rate = profiles[offset % len(profiles)]
        store = 'S%d' % (offset // len(profiles) % 10 + 1)
        yield ('E%d' % number, '模拟员工%03d' % number, kind, skills, certifications, store,
               rate + 100 * (offset // len(profiles) % 5))


def make_demo_state():
    """Default Friday-night leave scenario with a complete multi-store roster."""
    return make_store_scenario()


def make_regression_state():
    """Return fresh, JSON-serializable mock data for both sides of a week boundary."""
    availability = {
        'start_at': '2026-11-29T07:00:00+08:00',
        'end_at': '2026-11-30T02:00:00+08:00',
    }
    people = [
        ('E1', '小李', 'full_time', ['coffee'], ['senior_barista'], 'S1', 4000),
        ('E2', '小王', 'full_time', ['coffee'], ['senior_barista'], 'S1', 3000),
        ('E3', '小赵', 'full_time', ['coffee'], ['senior_barista'], 'S1', 2800),
        ('E4', '小周', 'part_time', ['service'], [], 'S1', 2000),
        ('E5', '小吴', 'part_time', ['service'], [], 'S1', 2200),
        ('E6', '小林', 'intern', ['coffee', 'service'], [], 'S2', 1600),
    ]
    people.extend(_additional_people(len(people) + 1))
    employees = [
        dict(id=eid, name=name, employment_type=kind, skills=list(skills), certifications=list(certs),
             store_id=store, hourly_rate=rate, availability=[dict(availability)])
        for eid, name, kind, skills, certs, store, rate in people
    ]
    shifts = [
        dict(id=sid, employee_id=eid, store_id='S1', role=role, status='scheduled',
             start_at='2026-11-29T07:00:00+08:00', end_at='2026-11-29T11:00:00+08:00')
        for sid, eid, role in [('B1', 'E1', 'senior'), ('B2', 'E4', 'part_time'),
                               ('B3', 'E5', 'part_time')]
    ]
    shifts.append(dict(id='B4', employee_id='E6', store_id='S2', role='service',
                       status='confirmed', start_at='2026-11-29T22:00:00+08:00',
                       end_at='2026-11-30T02:00:00+08:00'))
    worked_time = [
        dict(employee_id=eid, start_at='2026-11-%02dT09:00:00+08:00' % day,
             end_at='2026-11-%02dT%02d:00:00+08:00' % (day, 18 if eid == 'E2' or day == 26 else 19))
        for eid in ('E2', 'E3') for day in range(23, 27)
    ]
    # Purpose-built examples in the larger candidate pool.
    employees[6]['availability'][0]['end_at'] = '2026-11-29T09:00:00+08:00'
    worked_time.extend(dict(row, employee_id='E87') for row in list(worked_time)
                       if row['employee_id'] == 'E3')
    for sid, eid, store, role in [
        ('B5', 'E47', 'S1', 'service'),
        ('B6', 'E11', 'S2', 'senior'),
        ('B7', 'E13', 'S2', 'part_time'),
        ('B8', 'E53', 'S2', 'part_time'),
    ]:
        shifts.append(dict(demo_assignment(eid), id=sid, store_id=store, role=role,
                           status='scheduled'))
    leaves = [dict(id='L1', employee_id='E1', status='negotiating', reason='身体不适',
                   start_at='2026-11-29T08:00:00+08:00', end_at='2026-11-29T10:00:00+08:00',
                   affected_shift_ids=['B1'])]
    return dict(
        schema_version=1, version=0, employees=employees, shifts=shifts, worked_time=worked_time,
        leaves=leaves, events=[], invitations=[], approvals=[], logs=[], processed_requests={},
        snapshots=dict(original=[dict(row) for row in shifts],
                       after_leave=effective_shifts(shifts, leaves)),
        rules=dict(
            version='demo-v1', timezone='+08:00',
            weekly_limits=dict(full_time=40, part_time=24, intern=20),
            role_requirements=dict(
                senior=dict(skills=['coffee'], certifications=['senior_barista']),
                part_time=dict(skills=['service'], employment_types=['part_time']),
                service=dict(skills=['service']),
            ),
            coverage_requirements=[
                dict(store_id=store, start_at='2026-11-29T07:00:00+08:00',
                     end_at='2026-11-29T11:00:00+08:00', required=dict(senior=1, part_time=2))
                for store in ('S1', 'S2')
            ],
            cost_rules=dict(currency='CNY', hourly_rate_unit='fen'),
        ),
    )


def demo_assignment(employee_id='E2'):
    return dict(employee_id=employee_id, store_id='S1', role='senior',
                start_at='2026-11-29T07:00:00+08:00', end_at='2026-11-29T11:00:00+08:00')
