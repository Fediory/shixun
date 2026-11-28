import json
import unittest

from engine.api import calculate_metrics, calculate_weekly_hours, detect_gaps, find_candidates, solve_gaps
from engine.fixtures import make_demo_state
from engine.hours import interval
from engine.scenarios import make_store_scenario


class StoreScenarioTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.state = make_demo_state()

    def test_realistic_roster_has_no_baseline_gaps_or_limit_violations(self):
        state = self.state
        self.assertEqual(json.loads(json.dumps(state)), make_demo_state())
        baseline = make_store_scenario(with_leave=False)
        self.assertEqual(detect_gaps(baseline), [])
        self.assertEqual(baseline['shifts'], state['shifts'])
        self.assertEqual(len({row['id'] for row in state['employees']}), 400)
        self.assertEqual(len({row['store_id'] for row in state['shifts']}), 10)

        employees = {row['id']: row for row in state['employees']}
        employee_days = set()
        for shift in state['shifts']:
            employee = employees[shift['employee_id']]
            start, end = interval(shift)
            key = (employee['id'], shift['start_at'][:10])
            self.assertNotIn(key, employee_days)
            employee_days.add(key)
            self.assertEqual(shift['store_id'], employee['store_id'])
            self.assertTrue(any(left <= start < end <= right
                                for left, right in map(interval, employee['availability'])))
        for employee_id, employee in employees.items():
            limit = state['rules']['weekly_limits'][employee['employment_type']]
            hours = calculate_weekly_hours(state, employee_id)
            self.assertTrue(all(row['total_hours'] <= limit for row in hours.values()), employee_id)

    def test_login_examples_show_workdays_without_double_counting_hours(self):
        state = make_store_scenario(with_leave=False)
        for eid, count, total in [('E1', 5, 34), ('E2', 5, 36)]:
            shifts = [row for row in state['shifts'] if row['employee_id'] == eid]
            self.assertEqual(len(shifts), count)
            hours = calculate_weekly_hours(state, eid)['2026-11-23']
            self.assertEqual(hours['total_hours'], total)
        gap = dict(store_id='S1', role='senior', missing=1,
                   start_at='2026-11-28T09:00:00+08:00', end_at='2026-11-28T11:00:00+08:00')
        self.assertIn('E2', [row['employee_id'] for row in find_candidates(state, gap)['candidates']])

    def test_friday_leave_drives_candidate_filter_and_payroll(self):
        state = self.state
        gap, = detect_gaps(state)
        self.assertEqual(gap, dict(store_id='S1', role='senior', missing=1,
                                   start_at='2026-11-28T09:00:00+08:00',
                                   end_at='2026-11-28T11:00:00+08:00'))
        ranking = find_candidates(state, dict(gap, allow_cross_store=True))
        reasons = {row['employee_id']: {item['code'] for item in row['violations']}
                   for row in ranking['excluded']}
        self.assertIn('WEEKLY_HOURS_EXCEEDED', reasons['E3'])
        self.assertIn('OUTSIDE_AVAILABILITY', reasons['E6'])
        self.assertIn('SHIFT_CONFLICT', reasons['E7'])
        self.assertTrue(any(row['requires_transfer'] for row in ranking['candidates']))

        proposal, = solve_gaps(state, [gap])['assignments']
        self.assertEqual(proposal['employee_id'], 'E2')
        resolved = dict(state, shifts=state['shifts'] + [dict(proposal, status='confirmed', id='accepted')])
        self.assertEqual(detect_gaps(resolved), [])
        metrics = calculate_metrics(resolved)
        self.assertEqual(metrics['replacement_increment'], 6000)
        self.assertEqual(metrics['change_from_original'], -2000)
