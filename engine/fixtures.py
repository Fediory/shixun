"""Independent mock data for engine development and integration examples."""


def make_demo_state():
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
    employees = [
        dict(id=eid, name=name, employment_type=kind, skills=skills, certifications=certs,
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
    return dict(
        schema_version=1, version=0, employees=employees, shifts=shifts, worked_time=worked_time,
        leaves=[dict(id='L1', employee_id='E1', status='negotiating', reason='身体不适',
                     start_at='2026-11-29T08:00:00+08:00', end_at='2026-11-29T10:00:00+08:00',
                     affected_shift_ids=['B1'])],
        events=[], invitations=[], approvals=[], snapshots={}, logs=[], processed_requests={},
        rules=dict(
            version='demo-v1', timezone='+08:00',
            weekly_limits=dict(full_time=40, part_time=24, intern=20),
            role_requirements=dict(
                senior=dict(skills=['coffee'], certifications=['senior_barista']),
                part_time=dict(skills=['service'], employment_types=['part_time']),
                service=dict(skills=['service']),
            ),
            coverage_requirements=[
                dict(store_id='S1', start_at='2026-11-29T07:00:00+08:00',
                     end_at='2026-11-29T11:00:00+08:00', required=dict(senior=1, part_time=2)),
            ],
            cost_rules=dict(currency='CNY', hourly_rate_unit='fen'),
        ),
    )


def demo_assignment(employee_id='E2'):
    return dict(employee_id=employee_id, store_id='S1', role='senior',
                start_at='2026-11-29T07:00:00+08:00', end_at='2026-11-29T11:00:00+08:00')
