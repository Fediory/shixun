import copy
import json
import unittest

from engine.api import calculate_metrics, detect_gaps, find_candidates, solve_gaps
from engine.fixtures import demo_assignment, make_regression_state


def morning_gap(store='S1', role='senior', missing=1):
    gap = demo_assignment()
    del gap['employee_id']
    return dict(gap, store_id=store, role=role, missing=missing,
                start_at='2026-11-29T08:00:00+08:00', end_at='2026-11-29T10:00:00+08:00')


class PlanningTests(unittest.TestCase):
    def setUp(self):
        self.state = make_regression_state()

    def test_partial_leave_and_separate_store_demand(self):
        self.assertEqual(detect_gaps(self.state), [morning_gap()])
        self.state['shifts'] = [row for row in self.state['shifts'] if row['id'] != 'B6']
        expected = dict(morning_gap('S2'), start_at='2026-11-29T07:00:00+08:00',
                        end_at='2026-11-29T11:00:00+08:00')
        self.assertEqual(detect_gaps(self.state), [expected, morning_gap()])
        self.state['leaves'][0]['status'] = 'withdrawn'
        self.assertEqual(detect_gaps(self.state), [expected])

    def test_one_employee_cannot_cover_two_slots(self):
        duplicate = dict(next(row for row in self.state['shifts'] if row['id'] == 'B7'), id='B9')
        self.state['shifts'] = [row for row in self.state['shifts'] if row['id'] != 'B8'] + [duplicate]
        gap = next(row for row in detect_gaps(self.state) if row['store_id'] == 'S2')
        self.assertEqual((gap['role'], gap['missing']), ('part_time', 1))

        self.state['shifts'] = [
            dict(row, employee_id='E1') if row['id'] == 'B6' else row for row in self.state['shifts']
        ]
        # Before the leave, E1 is scheduled at both stores and can cover only one senior slot.
        gaps = [row for row in detect_gaps(self.state) if row['role'] == 'senior']
        self.assertIn(dict(morning_gap('S2'), start_at='2026-11-29T07:00:00+08:00',
                           end_at='2026-11-29T11:00:00+08:00'), gaps)

    def test_rank_candidates_and_explain_exclusions(self):
        result = find_candidates(self.state, morning_gap())
        self.assertEqual(result['candidates'][0]['employee_id'], 'E2')
        self.assertEqual(result['candidates'][0]['cost'], 6000)
        self.assertEqual(result['candidates'][0]['weekly_hours_by_week'], {'2026-11-23': 36})
        self.assertEqual(result['candidates'][0]['requires_transfer'], False)
        excluded = {row['employee_id']: row['violations'] for row in result['excluded']}
        for eid, reason in [('E7', 'OUTSIDE_AVAILABILITY'), ('E47', 'SHIFT_CONFLICT'),
                            ('E87', 'WEEKLY_HOURS_EXCEEDED'), ('E51', 'OTHER_STORE')]:
            self.assertIn(reason, {row['code'] for row in excluded[eid]})
        self.assertEqual(len(result['excluded']) + len(result['candidates']), 400)
        external = find_candidates(self.state, dict(morning_gap(), allow_cross_store=True))
        candidates = {row['employee_id']: row for row in external['candidates']}
        self.assertTrue(candidates['E51']['requires_transfer'])
        self.assertNotIn('E11', candidates)

    def test_three_stage_cost_and_hours_exclude_pending_shifts(self):
        self.state['snapshots']['scope'] = dict(
            store_id='S1', start_at='2026-11-29T07:00:00+08:00',
            end_at='2026-11-29T11:00:00+08:00')
        # Focus the cost example on the three morning roles and a whole-shift leave.
        def morning_roster(rows):
            return [row for row in rows if row['id'] in ('B1', 'B2', 'B3')]

        original = morning_roster(self.state['snapshots']['original'])
        self.state['snapshots']['original'] = original
        self.state['snapshots']['after_leave'] = original[1:]
        self.state['leaves'][0].update(start_at=original[0]['start_at'], end_at=original[0]['end_at'])
        self.state['shifts'] = original + [
            dict(demo_assignment(), id='R1', status='confirmed'),
            dict(demo_assignment('E3'), id='P1', status='pending'),
        ]
        result = calculate_metrics(self.state)
        self.assertEqual([result[key]['cost'] for key in ('original', 'after_leave', 'final')],
                         [32800, 16800, 28800])
        self.assertEqual((result['replacement_increment'], result['change_from_original']), (12000, -4000))
        self.assertEqual(result['replacement_hours_by_employee']['E2'], 4)
        self.assertEqual(result['change_from_original_hours_by_employee']['E1'], -4)
        self.assertEqual(result['final']['hours_by_employee']['E3'], 0)

    def test_solver_checks_tentative_assignments_and_reports_remaining(self):
        self.state['employees'] = [row for row in self.state['employees'] if row['id'] in ('E2', 'E3')]
        windows = [morning_gap(), morning_gap(role='service'), morning_gap('S2')]
        self.state['rules']['role_requirements']['service'] = dict(skills=['coffee'])
        expected_state = copy.deepcopy(self.state)
        result = solve_gaps(self.state, windows)
        self.assertEqual([row['employee_id'] for row in result['assignments']], ['E2'])
        self.assertEqual(result['unresolved_gaps'], [windows[1], windows[2]])
        self.assertEqual(self.state, expected_state)

    def test_pipeline_leaves_input_unchanged_and_proposals_can_fill_detected_gap(self):
        before = copy.deepcopy(self.state)
        gaps = detect_gaps(self.state)
        solved = solve_gaps(self.state, gaps)
        self.assertEqual(solved['unresolved_gaps'], [])
        self.assertEqual(self.state, before)
        self.state['shifts'].extend(dict(row, id='R%d' % i, status='confirmed')
                                    for i, row in enumerate(solved['assignments']))
        self.assertEqual(detect_gaps(self.state), [])
        metrics = calculate_metrics(self.state)
        self.assertEqual(metrics['replacement_increment'], 6000)
        self.assertEqual(json.loads(json.dumps(metrics)), metrics)
