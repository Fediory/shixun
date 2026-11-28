from copy import deepcopy
from datetime import timedelta
import unittest

from top_level import LocalDemoClient
from engine.api import find_candidates, calculate_metrics
from engine.costs import schedule_payroll, cover_payroll
from ui.engine_preview import preview_candidate


class CoverPayTests(unittest.TestCase):
    def pending(self):
        client = LocalDemoClient()
        state = client.get_preview_state()
        scope = state['snapshots']['scope']
        result = client.submit_leave_event('leave', dict(employee_id='E1',
            start_at=scope['start_at'], end_at=scope['end_at']), 0)
        invitation = next(row for row in result['data']['invitations'] if row['status'] == 'pending')
        self.assertEqual(invitation['employee_id'], 'E2')
        return client, result, invitation

    def test_quote_preview_actual_and_weekly_total_agree(self):
        client, result, invitation = self.pending()
        state = client.get_preview_state()
        candidate = next(row for row in find_candidates(state, state['events'][0]['gap'])['candidates']
                         if row['employee_id'] == 'E2')
        self.assertEqual(candidate['cost'], 7200)
        preview, violations = preview_candidate(state, candidate)
        self.assertFalse(violations)
        self.assertEqual(calculate_metrics(preview)['replacement_increment'], 7200)
        accepted = client.handle_candidate_reply('accept', invitation['id'], 'E2', 'yes',
                                                 expected_version=result['version'])
        self.assertTrue(accepted['ok'])
        metrics = accepted['data']['metrics']
        self.assertEqual(metrics['replacement_increment'], 7200)
        self.assertEqual(metrics['final']['subsidy_by_employee']['E2'], 1200)
        self.assertEqual(metrics['change_from_original'], -800)
        state = client.get_preview_state()
        shifts = [row for row in state['shifts'] if row['employee_id'] == 'E2']
        week = schedule_payroll(shifts, {'E2':3000})
        self.assertEqual(week['cost'], 115200)  # 36 regular hours + 2 cover hours
        self.assertEqual(week['hours_by_employee']['E2'], 38)
        self.assertEqual(accepted['data']['change_orders'][0]['metrics'], metrics)

    def test_partial_cover_only_pays_accepted_hour_and_keeps_gap(self):
        client, result, invitation = self.pending()
        accepted = client.handle_candidate_reply('partial', invitation['id'], 'E2', 'yes',
            start_at='2026-11-28T10:00:00+08:00', end_at='2026-11-28T11:00:00+08:00',
            expected_version=result['version'])
        self.assertTrue(accepted['ok'])
        metrics = accepted['data']['metrics']
        self.assertEqual(metrics['final']['cost_by_employee']['E2'], 3600)
        self.assertEqual(metrics['final']['subsidy_by_employee']['E2'], 600)
        self.assertEqual([(row['start_at'][11:16],row['end_at'][11:16]) for row in accepted['data']['gaps']], [('09:00','10:00')])

    def test_transfer_includes_same_premium(self):
        client = LocalDemoClient()
        reset = client.reset_demo_scenario('reset', 'transfer', 0)
        scope = client.get_preview_state()['snapshots']['scope']
        leave = client.submit_leave_event('leave',dict(employee_id='E1',start_at=scope['start_at'],end_at=scope['end_at']),reset['version'])
        event = leave['data']['events'][0]
        approval = client.approve_or_assign_transfer('approve',event['id'],'approve',expected_version=leave['version'])
        eid = approval['data']['events'][0]['transfer_candidates'][0]
        accepted = client.approve_or_assign_transfer('transfer',event['id'],'assign_transfer',
            {'employee_id':eid,'confirmed':True},approval['version'])
        self.assertTrue(accepted['ok'])
        rate = next(row['hourly_rate'] for row in accepted['data']['employees'] if row['id']==eid)
        self.assertEqual(accepted['data']['metrics']['replacement_increment'],cover_payroll(rate,timedelta(hours=2),1.2))
        self.assertEqual(next(row['pay_multiplier'] for row in accepted['data']['schedule'] if row['id'].startswith('transfer-')),1.2)

    def test_duplicate_intervals_do_not_duplicate_subsidy_and_fraction_rounds(self):
        row = dict(id='replacement-test',employee_id='E2',store_id='S1',status='confirmed',pay_multiplier=1.2,
                   start_at='2026-11-28T10:00:00+08:00',end_at='2026-11-28T10:15:00+08:00')
        result=schedule_payroll([row,deepcopy(row)],{'E2':3001})
        self.assertEqual(result['hours_by_employee']['E2'],.25)
        self.assertEqual(result['cost'],cover_payroll(3001,timedelta(minutes=15),1.2))
        self.assertEqual(result['subsidy_by_employee']['E2'],150)

if __name__=='__main__':
    unittest.main()
