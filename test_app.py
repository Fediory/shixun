import json
import unittest
from app import apply_message, seed, leave, reply, coverage, hours, parse_message
from workflow.deepseek import ModelUnavailable


class StaffingTests(unittest.TestCase):
    def test_normal_and_duplicate(self):
        s = seed()
        self.assertEqual(coverage(s), [])
        leave(s, 'E1', '2026-11-29', 7, 11)
        self.assertEqual(s['events'][0]['candidate'], 'E2')
        reply(s, 'EV1', 'E2', 'yes')
        self.assertEqual(coverage(s), [])
        self.assertEqual(hours(s, 'E2'), 36)
        with self.assertRaises(ValueError):
            reply(s, 'EV1', 'E2', 'yes')

    def test_refusal_and_limit(self):
        s = seed()
        leave(s, 'E1', '2026-11-29', 7, 11)
        self.assertTrue(any('周工时' in ' '.join(x['reasons']) for x in s['events'][0]['excluded'] if x['employee'] == 'E4'))
        reply(s, 'EV1', 'E2', 'no', '有课')
        self.assertEqual(s['events'][0]['candidate'], 'E3')
        reply(s, 'EV1', 'E3', 'no')
        self.assertEqual(s['events'][0]['status'], '待店长审批')
        self.assertEqual(len(coverage(s)), 4)

    def test_partial_leave(self):
        s = seed()
        leave(s, 'E1', '2026-11-29', 8, 10)
        self.assertEqual(len(coverage(s)), 2)
        reply(s, 'EV1', 'E2', 'yes')
        self.assertEqual(coverage(s), [])
        self.assertEqual(hours(s, 'E1'), 34)

    def test_revalidate(self):
        s = seed()
        leave(s, 'E1', '2026-11-29', 7, 11)
        s['employees'][1]['other_hours'] = 39
        reply(s, 'EV1', 'E2', 'yes')
        self.assertEqual(s['events'][0]['candidate'], 'E3')
        self.assertFalse(any(x['employee'] == 'E2' for x in s['shifts']))

    def test_new_leave_invalidates_invitation(self):
        s = seed()
        leave(s, 'E1', '2026-11-29', 7, 11)
        leave(s, 'E2', '2026-11-29', 7, 11)
        self.assertEqual(s['events'][0]['candidate'], 'E3')
        with self.assertRaises(ValueError):
            reply(s, 'EV1', 'E2', 'yes')

    def test_parse(self):
        self.assertEqual(parse_message(seed(), '小李 2026-11-29 7到11点请假', '2026-11-28'), ('E1', '2026-11-29', 7, 11))
        self.assertEqual(parse_message(seed(), '小李明天7到11点请假', '2026-11-28'), ('E1', '2026-11-29', 7, 11))
        with self.assertRaises(ValueError):
            parse_message(seed(), '明天来不了', '2026-11-28')

    def test_deepseek_message_cannot_override_explicit_fields(self):
        class Fake(object):
            def complete(self, messages):
                blob = json.dumps(messages, ensure_ascii=False)
                if '请假解析器' in blob:
                    return json.dumps({
                        'employee_id': 'E8', 'employee_name': '小林', 'date': '2026-12-01',
                        'start_hour': 1, 'end_hour': 2, 'reason': '发烧',
                    }, ensure_ascii=False)
                return json.dumps({'text': '小王你好，请于2026-11-29补上小李的班次'}, ensure_ascii=False)

        state = seed()
        apply_message(state, '小李 2026-11-29 发烧，7点到11点请假', '2026-11-28', Fake())
        event = state['events'][0]
        self.assertEqual(event['absent'], 'E1')
        self.assertEqual(event['gap']['date'], '2026-11-29')
        self.assertEqual((event['gap']['start'], event['gap']['end']), (7, 11))
        self.assertEqual(event['reason'], '发烧')
        self.assertEqual(event['parse_source'], 'model')
        self.assertIn('小王', event['invitation_text'])
        self.assertIn('2026-11-29', event['invitation_text'])

    def test_model_failure_does_not_create_a_leave(self):
        class Fake(object):
            def complete(self, messages):
                raise ModelUnavailable('DeepSeek 请求超时')

        state = seed()
        with self.assertRaises(ValueError):
            apply_message(state, '明天来不了', '2026-11-28', Fake())
        self.assertEqual(state['leaves'], [])
        self.assertEqual(state['events'], [])


if __name__ == '__main__':
    unittest.main()
