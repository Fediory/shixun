import copy
import json
import unittest

from engine.api import calculate_weekly_hours, validate_assignment
from engine.fixtures import demo_assignment, make_regression_state


class EngineTests(unittest.TestCase):
    def setUp(self):
        self.state = make_regression_state()

    def test_mock_is_serializable_and_has_independent_people_and_qualifications(self):
        self.assertEqual(json.loads(json.dumps(self.state)), self.state)
        employees = self.state['employees']
        self.assertEqual(len(employees), 400)
        self.assertEqual({row['id'] for row in employees}, {'E%d' % i for i in range(1, 401)})
        self.assertEqual({row['employment_type'] for row in employees}, {'full_time', 'part_time', 'intern'})
        intern = next(row for row in employees if row['id'] == 'E6')
        self.assertIn('coffee', intern['skills'])
        self.assertEqual(intern['certifications'], [])

    def test_generated_employees_work_with_engine(self):
        self.assertEqual(calculate_weekly_hours(self.state, 'E400'), {})
        employee = next(row for row in self.state['employees'] if row['id'] == 'E397')
        assignment = dict(demo_assignment('E397'), store_id=employee['store_id'], role='part_time')
        self.assertEqual(validate_assignment(self.state, assignment), dict(valid=True, violations=[]))
        violation, = validate_assignment(self.state, dict(assignment, employee_id='E400'))['violations']
        self.assertEqual(violation['code'], 'ROLE_MISMATCH')

    def test_cross_week_in_rule_timezone(self):
        # Same instants as the fixture, expressed in UTC.
        shift = next(row for row in self.state['shifts'] if row['id'] == 'B4')
        shift.update(start_at='2026-11-29T14:00:00Z', end_at='2026-11-29T18:00:00Z')
        hours = calculate_weekly_hours(self.state, 'E6')
        self.assertEqual(set(hours), {'2026-11-23', '2026-11-30'})
        self.assertEqual([row['scheduled_hours'] for row in hours.values()], [2, 2])

    def test_completed_and_planned_overlap_counts_once(self):
        self.state['worked_time'].append(dict(
            employee_id='E1', start_at='2026-11-29T07:00:00+08:00',
            end_at='2026-11-29T09:00:00+08:00'))
        self.state['shifts'].append(dict(self.state['shifts'][0], id='duplicate'))
        self.state['shifts'].append(dict(demo_assignment('E1'), id='pending', status='pending',
                                         start_at='2026-11-29T11:00:00+08:00',
                                         end_at='2026-11-29T12:00:00+08:00'))
        self.assertEqual(calculate_weekly_hours(self.state, 'E1')['2026-11-23'],
                         dict(completed_hours=2, scheduled_hours=2, total_hours=4))

    def test_weekly_limit_and_evidence(self):
        self.assertEqual(calculate_weekly_hours(self.state, 'E2')['2026-11-23']['total_hours'], 36)
        self.assertEqual(validate_assignment(self.state, demo_assignment()),
                         dict(valid=True, violations=[]))
        result = validate_assignment(self.state, demo_assignment('E3'))
        self.assertFalse(result['valid'])
        violation, = result['violations']
        self.assertEqual(violation['code'], 'WEEKLY_HOURS_EXCEEDED')
        self.assertEqual(violation['evidence'], dict(week_start='2026-11-23', current_hours=39,
                                                    additional_hours=4, projected_hours=43, limit_hours=40))

    def test_cross_week_assignment_checks_each_week(self):
        assignment = dict(demo_assignment('E3'), start_at='2026-11-29T22:00:00+08:00',
                          end_at='2026-11-30T02:00:00+08:00')
        violation, = validate_assignment(self.state, assignment)['violations']
        self.assertEqual(violation['code'], 'WEEKLY_HOURS_EXCEEDED')
        self.assertEqual(violation['evidence']['week_start'], '2026-11-23')
        self.assertEqual(violation['evidence']['additional_hours'], 2)

    def test_cross_store_conflict_and_touching_boundary(self):
        assignment = dict(demo_assignment('E6'), role='service', start_at='2026-11-29T21:00:00+08:00',
                          end_at='2026-11-29T23:00:00+08:00')
        violation, = validate_assignment(self.state, assignment)['violations']
        self.assertEqual(violation['code'], 'SHIFT_CONFLICT')
        self.assertEqual(violation['evidence']['store_id'], 'S2')
        assignment['end_at'] = '2026-11-29T22:00:00+08:00'
        self.assertTrue(validate_assignment(self.state, assignment)['valid'])

    def test_role_availability_and_partial_leave(self):
        result = validate_assignment(self.state, demo_assignment('E6'))
        self.assertEqual(result['violations'][0]['evidence']['missing_certifications'], ['senior_barista'])
        assignment = dict(demo_assignment('E6'), role='part_time')
        self.assertEqual(validate_assignment(self.state, assignment)['violations'][0]['code'], 'ROLE_MISMATCH')
        assignment = dict(demo_assignment(), start_at='2026-11-29T06:00:00+08:00',
                          end_at='2026-11-29T08:00:00+08:00')
        self.assertEqual(validate_assignment(self.state, assignment)['violations'][0]['code'],
                         'OUTSIDE_AVAILABILITY')
        # Isolate leave checking from the previously scheduled shift.
        self.state['shifts'].pop(0)
        assignment = demo_assignment('E1')
        self.assertEqual(validate_assignment(self.state, assignment)['violations'][0]['code'], 'LEAVE_CONFLICT')
        assignment['end_at'] = '2026-11-29T08:00:00+08:00'
        self.assertTrue(validate_assignment(self.state, assignment)['valid'])

    def test_invalid_time_and_no_mutation(self):
        assignment = demo_assignment()
        snapshot = copy.deepcopy((self.state, assignment))
        calculate_weekly_hours(self.state, 'E2')
        validate_assignment(self.state, assignment)
        self.assertEqual((self.state, assignment), snapshot)
        assignment['start_at'] = '2026-11-29T07:00:00'
        self.assertEqual(validate_assignment(self.state, assignment)['violations'][0]['code'], 'INVALID_INPUT')
