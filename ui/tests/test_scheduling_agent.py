import tempfile
import unittest
from copy import deepcopy
from pathlib import Path

from shared_store import SharedScheduleStore
from top_level import LocalDemoClient, SharedScheduleClient
from ui.employee_access import EmployeeClient
from workflow.scheduling_agent import draft_leave, draft_reply, rank_candidates, inspect_upcoming, review_upcoming


class Model:
    def __init__(self, response):
        self.response = response
        self.calls = []
        self.profiles = []

    def run_agent(self, system, data, tools):
        if "read_candidate_schedules" in tools:
            self.profiles = tools["read_candidate_schedules"]["call"]([row["employee_id"] for row in data["candidates"]])
        else:
            for spec in tools.values():
                spec["call"]()
        return self.complete_json(system, data)

    def complete_json(self, system, data):
        self.calls.append(data)
        return deepcopy(self.response)


class AgentFlowTests(unittest.TestCase):
    def setUp(self):
        self.client = LocalDemoClient()
        self.initial = self.client.get_preview_state()
        scope = self.initial['snapshots']['scope']
        self.payload = dict(employee_id='E1', start_at=scope['start_at'], end_at=scope['end_at'])

    def leave(self):
        return self.client.submit_leave_event('leave', self.payload, expected_version=0)

    def test_plain_text_leave_keeps_explicit_time_and_identity(self):
        model = Model(dict(employee_id='E2', date='2026-11-29', start='08:00', end='15:00', reason='个人事务'))
        result = draft_leave(self.initial, 'E1', '我周六九点到十一点请假', '2026-11-28', model)
        self.assertTrue(result['ok'], result)
        self.assertEqual(result['payload']['employee_id'], 'E1')
        self.assertEqual(result['payload']['start_at'], self.payload['start_at'])
        self.assertEqual(result['payload']['end_at'], self.payload['end_at'])
        self.assertFalse(draft_leave(self.initial, 'E1', '今天8点到10点请假', '2026-11-28')['ok'])
        self.assertFalse(draft_leave(self.initial, 'E1', '今天上午有事', '2026-11-28')['ok'])
        self.assertEqual(self.client.get_revision(), 0)

    def test_model_rank_reads_calendar_and_cannot_add_unqualified_candidate(self):
        self.leave()
        state = self.client.get_preview_state()
        gap = state['events'][0]['gap']
        base = rank_candidates(state, gap, use_model=False)
        order = [row['employee_id'] for row in reversed(base['candidates'])]
        model = Model(dict(order=order, reasons={order[0]: ['hours', 'invented_reason']}))
        result = rank_candidates(state, gap, model=model)
        self.assertEqual(result['source'], 'model')
        self.assertEqual([row['employee_id'] for row in result['candidates']], order)
        self.assertEqual(len(model.profiles[0]['calendar']), 7)
        malicious = rank_candidates(state, gap, model=Model(dict(order=['E3'])))
        self.assertEqual(malicious['source'], 'fallback')
        self.assertNotIn('E3', [row['employee_id'] for row in malicious['candidates']])

    def test_checkin_changes_real_invitation_and_decline_is_respected(self):
        self.leave()
        self.client.refresh_agent_rankings()
        state = self.client.get_preview_state()
        invitation = next(row for row in state['invitations'] if row['status'] == 'pending')
        employee = EmployeeClient(self.client, invitation['employee_id'])
        result = employee.update_employee_checkin('checkin', dict(day='2026-11-28', energy='希望休息',
                    mood='有些压力', willingness='本周不补班', note='本周需要休息'), state['version'])
        self.assertTrue(result['ok'])
        self.client.refresh_agent_rankings()
        state = self.client.get_preview_state()
        self.assertNotEqual(state['events'][0]['candidate'], invitation['employee_id'])
        self.assertNotIn(invitation['employee_id'], [row['employee_id'] for row in state['events'][0]['ranking']])
        stale = employee.reply_to_invitation('old-reply', invitation['id'], 'yes', expected_version=state['version'])
        self.assertEqual(stale['code'], 'STALE_INVITATION')
        self.assertTrue(inspect_upcoming(state, 'S1', '2026-11-28')['gaps'])

    def test_partial_cover_preserves_unfilled_segment_and_is_idempotent(self):
        self.leave()
        state = self.client.get_preview_state()
        invitation = next(row for row in state['invitations'] if row['status'] == 'pending')
        gap = state['events'][0]['gap']
        draft = draft_reply('可以，十点以后能来', gap)
        self.assertTrue(draft['ok'])
        employee = EmployeeClient(self.client, invitation['employee_id'])
        result = employee.reply_to_invitation('partial', invitation['id'], draft['answer'],
                    start_at=draft['start_at'], end_at=draft['end_at'], expected_version=state['version'])
        self.assertTrue(result['ok'], result)
        new = self.client.get_dashboard_state()
        self.assertEqual([(row['start_at'][11:16], row['end_at'][11:16]) for row in new['data']['gaps']], [('09:00','10:00')])
        self.assertEqual(len(new['data']['change_orders']), 1)
        replay = employee.reply_to_invitation('partial', invitation['id'], draft['answer'],
                    start_at=draft['start_at'], end_at=draft['end_at'], expected_version=state['version'])
        self.assertEqual(replay, result)
        self.assertEqual(self.client.get_revision(), new['version'])
        self.assertFalse(draft_reply('如果不下雨也许能来', gap)['ok'])
        self.assertFalse(draft_reply('可以，10:99以后能来', gap)['ok'])

    def test_incomplete_calendar_query_cannot_become_model_ranking(self):
        self.leave()
        state = self.client.get_preview_state()
        gap = state['events'][0]['gap']
        order = [row['employee_id'] for row in rank_candidates(state, gap, use_model=False)['candidates']]
        model = Model(dict(order=order))
        model.run_agent = lambda system, data, tools: dict(order=order)
        self.assertEqual(rank_candidates(state, gap, model=model)['source'], 'fallback')

    def test_proactive_agent_cannot_invent_issues(self):
        self.leave()
        state = self.client.get_preview_state()
        result = review_upcoming(state, 'S1', '2026-11-28', Model(dict(order=['invented'])))
        self.assertEqual(result['source'], 'fallback')
        self.assertTrue(result['issues'])
        self.assertNotIn('invented', [row['id'] for row in result['issues']])

    def test_employee_cannot_reply_for_someone_else(self):
        self.leave()
        state = self.client.get_preview_state()
        invitation = next(row for row in state['invitations'] if row['status'] == 'pending')
        result = EmployeeClient(self.client, 'E1').reply_to_invitation('spoof', invitation['id'], 'yes', expected_version=state['version'])
        self.assertFalse(result['ok'])
        self.assertEqual(self.client.get_revision(), state['version'])

    def test_stale_plan_cannot_override_new_checkin(self):
        self.leave()
        state = self.client.get_preview_state()
        event = state['events'][0]
        review = rank_candidates(state, event['gap'], policy='cost', use_model=False)
        self.client.update_employee_checkin('status', 'E2', dict(day='2026-11-28', energy='希望休息',
                   mood='心情平稳', willingness='可以询问'), state['version'])
        stale = self.client.apply_agent_review('plan', review, event['id'], expected_version=state['version'])
        self.assertEqual(stale['code'], 'VERSION_CONFLICT')

    def test_shared_store_persists_checkin_and_model_review(self):
        with tempfile.TemporaryDirectory() as directory:
            path = str(Path(directory) / 'shared.sqlite3')
            one = SharedScheduleClient(SharedScheduleStore(sqlite_path=path))
            two = SharedScheduleClient(SharedScheduleStore(sqlite_path=path))
            one.get_dashboard_state()
            one.submit_leave_event('leave', self.payload, 0)
            state = one.get_preview_state()
            review = rank_candidates(state, state['events'][0]['gap'], use_model=False)
            order = [row['employee_id'] for row in review['candidates']]
            one.refresh_agent_rankings(Model(dict(order=order)))
            other = two.get_preview_state()
            self.assertEqual(other['events'][0]['agent_review']['source'], 'model')
            self.assertEqual(other['events'][0]['candidate'], order[0])
            response = EmployeeClient(two, 'E2').update_employee_checkin('checkin', dict(day='2026-11-28',
                energy='精力充足', mood='心情平稳', willingness='愿意补班'), other['version'])
            self.assertTrue(response['ok'])
            self.assertEqual(one.get_preview_state()['employee_checkins']['E2']['2026-11-23']['energy'], '精力充足')


if __name__ == '__main__':
    unittest.main()
