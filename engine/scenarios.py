"""Deterministic chain-store scenarios based on the training brief."""

from collections import defaultdict
from datetime import date, datetime, time, timedelta, timezone
from random import Random

from .coverage import effective_shifts


WEEK_START = date(2026, 11, 23)
FRIDAY = WEEK_START + timedelta(days=4)
SATURDAY = FRIDAY + timedelta(days=1)
NAMES = {
    'E1': '林小满', 'E2': '周拿铁', 'E3': '赵不熬', 'E4': '叶豆豆',
    'E5': '吴奶盖', 'E6': '陈泡泡', 'E7': '宋小焙', 'E8': '郑半糖',
    'E9': '唐可颂', 'E10': '苏布丁', 'E53': '许浓缩',
}
LOCAL_TIME = timezone(timedelta(hours=8))
WEEKLY_LIMITS = {'full_time': 40, 'part_time': 24, 'intern': 20}

# Store sizes, opening patterns and headcounts are scenario assumptions.
STORE_PROFILES = (
    ('枢纽店', 52, 'transit'),
    ('中心广场店', 48, 'mall'),
    ('科技园店', 46, 'office'),
    ('滨河广场店', 44, 'mall'),
    ('书城店', 42, 'mall'),
    ('商务中心店', 40, 'office'),
    ('学府店', 38, 'community'),
    ('邻里中心店', 34, 'community'),
    ('花园路店', 30, 'community'),
    ('东门店', 26, 'community'),
)

SENIOR = ('full_time', ('coffee', 'service'), ('senior_barista',), 3200, 4200)
BARISTA = ('full_time', ('coffee', 'service'), (), 2600, 3300)
PART_TIME = ('part_time', ('service',), (), 1900, 2600)
INTERN = ('intern', ('coffee', 'service'), (), 1600, 2100)
PROFILES = (SENIOR, SENIOR, SENIOR, BARISTA, BARISTA,
            PART_TIME, PART_TIME, PART_TIME, PART_TIME, INTERN)


def _span(day, start, end):
    # Hours are multiples of 30 minutes in the synthetic roster.
    midnight = datetime.combine(day, time(), LOCAL_TIME)
    return dict(start_at=(midnight + timedelta(hours=start)).isoformat(),
                end_at=(midnight + timedelta(hours=end)).isoformat())


def _availability(rng, kind):
    choices = {
        'full_time': [(7, 17), (7, 21), (11, 21), (13, 21), (7, 21), None],
        'part_time': [(7, 12), (7, 17), (11, 17), (16, 21), (16, 21), (7, 21), (7, 21), None],
        'intern': [(7, 12), (11, 17), (11, 21), (16, 21), (7, 21), None],
    }
    return {day: rng.choice(choices[kind]) for day in
            (SATURDAY + timedelta(days=offset) for offset in range(3))}


def _history(rng, employee, fixed, core):
    kind = employee['employment_type']
    days = [WEEK_START + timedelta(days=offset) for offset in range(5)]
    if fixed:
        sizes = {'E1': [8, 8, 8, 8], 'E2': [7, 7, 7, 7, 8],
                 'E3': [8, 8, 8, 8, 7], 'E6': [7, 7, 7], 'E7': [8, 8, 8, 8]}
        durations = sizes[employee['id']]
        return [dict(_span(day, 8, 8 + hours), employee_id=employee['id'])
                for day, hours in zip(days, durations)]
    counts, minimum, maximum = {
        'full_time': ([3, 4, 5], 6, 8),
        'part_time': ([2, 3, 4], 3, 5),
        'intern': ([2, 3], 4, 5),
    }[kind]
    if core:
        # Leave enough weekly hours for the weekend rotation to be feasible.
        counts, minimum, maximum = {
            'full_time': ([4], 6, 7.5),
            'part_time': ([3, 4], 3, 3.5),
            'intern': ([2], 4, 5),
        }[kind]
    records = []
    for day in sorted(rng.sample(days, rng.choice(counts))):
        duration = rng.randint(int(2 * minimum), int(2 * maximum)) / 2
        # The Friday evening snapshot omits any work after 20:30.
        end_of_day = 20 if day == FRIDAY else 21
        start = rng.choice([7.5, 9, 11, end_of_day - duration])
        records.append(dict(_span(day, start, start + duration), employee_id=employee['id']))
    return records


def _employees(stores, rng):
    people, availability, worked = [], {}, []
    fixed_people = {
        'E1': (SENIOR, 4000, (9, 11)),
        'E2': (SENIOR, 3000, (9, 11)),
        'E3': (SENIOR, 2800, (9, 11)),
        'E6': (SENIOR, 3400, (9, 10)),
        'E7': (SENIOR, 3500, (9, 11)),
    }
    for store in stores:
        core_count = defaultdict(int)
        for index in range(store['employee_count']):
            number = len(people) + 1
            eid = 'E%d' % number
            fixed = fixed_people.get(eid)
            profile = fixed[0] if fixed else PROFILES[index % len(PROFILES)]
            kind, skills, certs, low, high = profile
            windows = _availability(rng, kind)
            group = 'senior' if certs else 'part_time' if kind == 'part_time' else 'service'
            core = not fixed and core_count[group] < {'senior': 4, 'part_time': 6, 'service': 5}[group]
            if core:
                core_count[group] += 1
                # The rotating crew can work any one block on each roster date.
                windows = dict.fromkeys(windows, (7, 21))
            if fixed:
                windows[SATURDAY] = fixed[2]
                windows[SATURDAY + timedelta(days=1)] = None
            employee = dict(
                id=eid, name=NAMES.get(eid, '模拟员工%03d' % number),
                employment_type=kind, skills=list(skills), certifications=list(certs),
                store_id=store['id'], hourly_rate=fixed[1] if fixed else rng.randrange(low, high + 1, 100),
                availability=[_span(day, *window) for day, window in windows.items()
                              if window is not None],
            )
            availability[eid] = windows
            people.append(employee)
            worked.extend(_history(rng, employee, fixed, core))
    return people, availability, worked


def _blocks(kind, day):
    if kind == 'transit':
        return (
            (7, 9, {'senior': 1, 'part_time': 1, 'service': 1}),
            (9, 11, {'senior': 1, 'part_time': 2, 'service': 2}),
            (11, 14, {'senior': 1, 'part_time': 2, 'service': 1}),
            (14, 16, {'senior': 1, 'part_time': 2, 'service': 1}),
            (16, 21, {'senior': 1, 'part_time': 1, 'service': 1}),
        )
    morning_service = 2 if kind == 'transit' or (kind == 'office' and day.weekday() < 5) else 1
    afternoon_service = 2 if kind == 'mall' and day.weekday() >= 5 else 1
    return (
        (7.5, 11.5, {'senior': 1, 'part_time': 2, 'service': morning_service}),
        (11.5, 16.5, {'senior': 1, 'part_time': 2, 'service': afternoon_service}),
        (16.5, 21, {'senior': 1, 'part_time': 1, 'service': 1}),
    )


def _qualifies(employee, role):
    if role == 'senior':
        return 'senior_barista' in employee['certifications']
    return 'service' in employee['skills'] and (
        role != 'part_time' or employee['employment_type'] == 'part_time')


def _match_day(choices):
    assigned = {}

    def place(slot, seen):
        for eid in choices[slot]:
            if eid not in assigned:
                assigned[eid] = slot
                return True
        for eid in choices[slot]:
            if eid not in seen:
                seen.add(eid)
                if place(assigned[eid], seen):
                    assigned[eid] = slot
                    return True
        return False

    for slot in sorted(choices, key=lambda key: len(choices[key])):
        if not place(slot, set()):
            raise ValueError('模拟排班覆盖不足：%g 点 %s' % (slot[0], slot[2]))
    return {slot: eid for eid, slot in assigned.items()}


def _planned_roster(stores, employees, availability, worked, rng):
    by_store = defaultdict(list)
    for employee in employees:
        by_store[employee['store_id']].append(employee)
    hours = defaultdict(float)
    for row in worked:
        start, end = (datetime.fromisoformat(row[key]) for key in ('start_at', 'end_at'))
        hours[WEEK_START, row['employee_id']] += (end - start).total_seconds() / 3600
    shifts, windows = [], []
    for offset in range(2):
        day = SATURDAY + timedelta(days=offset)
        week = day - timedelta(days=day.weekday())
        for store in stores:
            store_id = store['id']
            roster = list(by_store[store_id])
            rng.shuffle(roster)
            slots, choices = [], {}
            for start, end, required in _blocks(store['kind'], day):
                timing = _span(day, start, end)
                windows.append(dict(timing, store_id=store_id, required=required))
                focus = day == SATURDAY and store_id == 'S1' and start == 9
                # Reserve the on-call and near-limit profiles for the leave scenario.
                reserved = {'E1', 'E2', 'E3', 'E6', 'E7'} if day == SATURDAY else set()
                for role, count in required.items():
                    forced = {'senior': 'E1', 'service': 'E7'}.get(role) if focus else None
                    eligible = []
                    for employee in roster:
                        eid = employee['id']
                        available = availability[eid][day]
                        if ((eid in reserved and eid != forced) or not available
                                or not available[0] <= start < end <= available[1]
                                or not _qualifies(employee, role)
                                or hours[week, eid] + end - start > WEEKLY_LIMITS[employee['employment_type']]):
                            continue
                        eligible.append(employee)
                    if role == 'service':
                        # Keep scarce seniors and part-time staff for their dedicated slots.
                        eligible.sort(key=lambda row: (bool(row['certifications']),
                                                      row['employment_type'] == 'part_time',
                                                      hours[week, row['id']]))
                    else:
                        eligible.sort(key=lambda row: hours[week, row['id']])
                    pool = [row['id'] for row in eligible]
                    for index in range(count):
                        slot = (start, end, role, index)
                        slots.append(slot)
                        if forced and index == 0:
                            choices[slot] = [forced] if forced in pool else []
                        else:
                            choices[slot] = [eid for eid in pool if eid != forced]
            try:
                assigned = _match_day(choices)
            except ValueError as error:
                raise ValueError('%s %s %s' % (store_id, day.isoformat(), error)) from error
            for start, end, role, index in slots:
                eid = assigned[start, end, role, index]
                shifts.append(dict(_span(day, start, end), id='RS%03d' % (len(shifts) + 1),
                                   store_id=store_id, employee_id=eid, role=role,
                                   status='scheduled'))
                hours[week, eid] += end - start
    return shifts, windows


def _weekday_roster(stores, employees, shifts, worked):
    """Schedule the five worked days before the Friday snapshot."""
    fixed = {'E1', 'E2', 'E3', 'E6', 'E7'}
    hours = defaultdict(float)
    for row in shifts:
        start, end = (datetime.fromisoformat(row[key]) for key in ('start_at', 'end_at'))
        hours[row['employee_id']] += (end - start).total_seconds() / 3600
    weekday_shifts, demand = [], []
    for offset in range(5):
        day = WEEK_START + timedelta(days=offset)
        for store in stores:
            crew = [row for row in employees if row['store_id'] == store['id'] and row['id'] not in fixed]
            choices = {}
            for start, end in ((7, 13), (13, 19)):
                active_block = _span(day, start, end)
                required = dict(senior=1, part_time=2, service=1)
                demand.append(dict(active_block, store_id=store['id'], required=required))
                for role, count in required.items():
                    pool = sorted(
                        (row for row in crew if _qualifies(row, role)
                         and hours[row['id']] + end - start <= WEEKLY_LIMITS[row['employment_type']]),
                        key=lambda row: (hours[row['id']], row['id']),
                    )
                    for index in range(count):
                        choices[start, end, role, index] = [row['id'] for row in pool]
            assigned = _match_day(choices)
            crew_by_id = {row['id']: row for row in crew}
            for start, end, role, index in choices:
                eid = assigned[start, end, role, index]
                window = _span(day, start, end)
                crew_by_id[eid]['availability'].append(window)
                weekday_shifts.append(dict(window, id='WD%03d' % (len(weekday_shifts) + 1),
                                           store_id=store['id'], employee_id=eid, role=role,
                                           status='scheduled'))
                hours[eid] += end - start

    # Published weekday shifts and their worked hours describe the same intervals.
    completed = [row for row in worked if row['employee_id'] in fixed]
    completed.extend({key: row[key] for key in ('employee_id', 'start_at', 'end_at')}
                     for row in weekday_shifts)
    # Publish the two login examples' existing work records in the visible roster.
    # The hours engine unions these intervals with worked_time, avoiding double counting.
    employees_by_id = {row['id']: row for row in employees}
    for record in worked:
        eid = record['employee_id']
        if eid not in {'E1', 'E2'}:
            continue
        window = {key: record[key] for key in ('start_at', 'end_at')}
        employee = employees_by_id[eid]
        employee['availability'].append(dict(window))
        weekday_shifts.append(dict(window, id='DEMO_%s_%s' % (eid, record['start_at'][:10]),
                                   store_id=employee['store_id'], employee_id=eid,
                                   role='senior', status='scheduled'))
    return weekday_shifts, demand, completed


def make_store_scenario(with_leave=True):
    """Create an independent Friday-night state with seven days of staffing."""
    rng = Random(20261127)
    stores = [dict(id='S%d' % number, name=name, kind=kind, employee_count=count)
              for number, (name, count, kind) in enumerate(STORE_PROFILES, 1)]
    employees, availability, worked = _employees(stores, rng)
    shifts, demand = _planned_roster(stores, employees, availability, worked, rng)
    affected = next(row for row in shifts if row['employee_id'] == 'E1')
    weekdays, weekday_demand, worked = _weekday_roster(stores, employees, shifts, worked)
    shifts = weekdays + shifts
    demand = weekday_demand + demand
    as_of = _span(FRIDAY, 20.5, 21)['start_at']
    leaves = []
    if with_leave:
        leaves.append(dict(
            id='L1', employee_id='E1', start_at=affected['start_at'], end_at=affected['end_at'],
            reason='身体不适', source_message='店长，我是林小满，今晚发烧，明天早上九点到十一点的班来不了。',
            status='pending_solve', submitted_at=as_of, affected_shift_ids=[affected['id']],
        ))
    return dict(
        schema_version=1, version=0, scenario_id='friday_leave' if with_leave else 'baseline',
        as_of=as_of, stores=stores, employees=employees, shifts=shifts, worked_time=worked,
        leaves=leaves, events=[], invitations=[], approvals=[], logs=[], processed_requests={},
        snapshots=dict(original=[dict(row) for row in shifts],
                       after_leave=effective_shifts(shifts, leaves),
                       scope=dict(store_id='S1', **_span(SATURDAY, 9, 11))),
        rules=dict(
            version='chain-demo-v1', timezone='+08:00', weekly_limits=dict(WEEKLY_LIMITS),
            role_requirements=dict(
                senior=dict(skills=['coffee'], certifications=['senior_barista']),
                part_time=dict(skills=['service'], employment_types=['part_time']),
                service=dict(skills=['service']),
            ),
            coverage_requirements=demand,
            cost_rules=dict(currency='CNY', hourly_rate_unit='fen', cover_multiplier=1.2),
        ),
    )
