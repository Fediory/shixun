import io
import json
import unittest
import urllib.error

from workflow.message_parse import draft_invitation, parse_leave_message
from workflow.deepseek import DeepSeekClient, ModelUnavailable


class FakeClient(object):
    def __init__(self, payload=None, error=None):
        self.payload = payload
        self.error = error
        self.calls = 0

    def complete(self, messages):
        self.calls += 1
        if self.error:
            raise self.error
        blob = json.dumps(messages, ensure_ascii=False)
        if isinstance(self.payload, dict):
            return json.dumps(self.payload, ensure_ascii=False)
        return self.payload(blob)


EMPLOYEES = [{'id': 'E1', 'name': '小李'}, {'id': 'E2', 'name': '小王'}, {'id': 'E8', 'name': '小林'}]


def context():
    return {'today': '2026-11-28', 'employees': EMPLOYEES}


class ParseTests(unittest.TestCase):
    def test_model_date_is_used_only_when_the_message_has_a_week_cue(self):
        client = FakeClient({
            'employee_id': 'E8', 'employee_name': '小林', 'date': '2026-11-29',
            'start_hour': 9, 'end_hour': 12, 'reason': '发烧',
        })
        result = parse_leave_message('小李下周发烧，7点到11点请假', context(), client)
        self.assertEqual(result['code'], 'OK')
        self.assertEqual(result['source'], 'model')
        self.assertEqual(result['fields']['employee_id'], 'E1')
        self.assertEqual(result['fields']['date'], '2026-11-29')
        self.assertEqual((result['fields']['start_hour'], result['fields']['end_hour']), (7, 11))
        self.assertEqual(result['fields']['reason'], '发烧')

    def test_explicit_text_overrides_a_wrong_model_date(self):
        client = FakeClient({'date': '2026-12-01', 'start_hour': 1, 'end_hour': 2, 'employee_id': 'E2'})
        result = parse_leave_message('小李 2026-11-29 7到11点请假', context(), client)
        self.assertEqual(result['fields']['employee_id'], 'E1')
        self.assertEqual(result['fields']['date'], '2026-11-29')
        self.assertEqual((result['fields']['start_hour'], result['fields']['end_hour']), (7, 11))

    def test_chinese_hours_and_relative_day_do_not_need_a_correct_model(self):
        client = FakeClient(error=ModelUnavailable('未配置 DEEPSEEK_API_KEY'))
        result = parse_leave_message('小李明天七点到十一点请假', context(), client)
        self.assertTrue(result['ok'])
        self.assertEqual(result['source'], 'rules')
        self.assertIsNone(result['warning'])
        self.assertEqual(result['fields']['date'], '2026-11-29')
        self.assertEqual((result['fields']['start_hour'], result['fields']['end_hour']), (7, 11))

    def test_missing_name_is_not_filled_from_the_model(self):
        client = FakeClient({'employee_id': 'E1', 'employee_name': '小李', 'date': '2026-11-29',
                              'start_hour': 7, 'end_hour': 11})
        result = parse_leave_message('明天7到11点请假', context(), client)
        self.assertEqual(result['code'], 'NEEDS_INPUT')
        self.assertIsNone(result['fields']['employee_id'])
        self.assertIn('employee', result['missing'])
        self.assertTrue(result['questions'])

    def test_two_names_are_a_question_even_if_the_model_picks_one(self):
        client = FakeClient({'employee_id': 'E1', 'date': '2026-11-29', 'start_hour': 7, 'end_hour': 11})
        result = parse_leave_message('小李和小王明天7到11点请假', context(), client)
        self.assertEqual(result['code'], 'NEEDS_INPUT')
        self.assertIsNone(result['fields']['employee_id'])

    def test_fractional_hours_are_rejected(self):
        client = FakeClient({'employee_id': 'E1', 'date': '2026-11-29', 'start_hour': 7, 'end_hour': 11})
        result = parse_leave_message('小李 2026-11-29 7点半到11点请假', context(), client)
        self.assertEqual(result['code'], 'NEEDS_INPUT')
        self.assertIn('time_fraction', result['missing'])
        self.assertIsNone(result['fields']['start_hour'])

    def test_model_outage_keeps_the_limited_format_and_blocks_free_text(self):
        client = FakeClient(error=ModelUnavailable('DeepSeek 请求超时'))
        parsed = parse_leave_message('小李 2026-11-29 7到11点请假', context(), client)
        self.assertTrue(parsed['ok'])
        self.assertIn('请求超时', parsed['warning'])
        blocked = parse_leave_message('小李下周六请假', context(), client)
        self.assertEqual(blocked['code'], 'MODEL_UNAVAILABLE')
        self.assertEqual(blocked['fields']['employee_id'], 'E1')
        self.assertIsNone(blocked['fields']['date'])
        self.assertIsNone(blocked['fields']['start_hour'])
        self.assertTrue(any('leave' in item for item in blocked['questions']))

    def test_empty_message_does_not_call_the_model(self):
        client = FakeClient({'employee_id': 'E1'})
        result = parse_leave_message('   ', context(), client)
        self.assertEqual(result['code'], 'NEEDS_INPUT')
        self.assertEqual(client.calls, 0)

    def test_invitation_uses_template_when_the_model_changes_the_person(self):
        client = FakeClient({'text': '小林你好，请于2026-11-29来上班'})
        text = draft_invitation({
            'candidate_name': '小王', 'absent_name': '小李', 'date': '2026-11-29',
            'start_hour': 7, 'end_hour': 11, 'role': '持证资深咖啡师', 'reason': '',
        }, client)
        self.assertIn('小王', text)
        self.assertIn('小李', text)
        self.assertNotIn('小林', text)


class ClientTests(unittest.TestCase):
    def test_request_uses_deepseek_and_hides_the_key(self):
        captured = []

        def urlopen(request, timeout=None):
            captured.append((request, timeout))
            payload = {'choices': [{'message': {'content': '{"ok": true}'}}]}
            return io.BytesIO(json.dumps(payload).encode('utf-8'))

        client = DeepSeekClient(api_key='sk-test', load_env=False, urlopen=urlopen, timeout=5)
        self.assertEqual(client.complete([{'role': 'user', 'content': '请输出 JSON'}]), '{"ok": true}')
        request, timeout = captured[0]
        self.assertEqual(request.full_url, 'https://api.deepseek.com/chat/completions')
        self.assertEqual(request.get_header('Authorization'), 'Bearer sk-test')
        self.assertEqual(timeout, 5)
        body = json.loads(request.data.decode('utf-8'))
        self.assertEqual(body['model'], 'deepseek-flash')
        self.assertEqual(body['thinking'], {'type': 'disabled'})
        self.assertNotIn('sk-test', request.data.decode('utf-8'))

    def test_missing_key_does_not_open_a_request(self):
        def urlopen(request, timeout=None):
            raise AssertionError('should not call the network')

        client = DeepSeekClient(api_key='', load_env=False, urlopen=urlopen)
        with self.assertRaises(ModelUnavailable) as caught:
            client.complete([{'role': 'user', 'content': 'JSON'}])
        self.assertIn('DEEPSEEK_API_KEY', str(caught.exception))

    def test_http_error_does_not_echo_the_response_body(self):
        def urlopen(request, timeout=None):
            raise urllib.error.HTTPError(
                request.full_url, 401, 'Unauthorized', None,
                io.BytesIO('{"error":"bad sk-secret"}'.encode('utf-8')))

        client = DeepSeekClient(api_key='sk-secret', load_env=False, urlopen=urlopen)
        with self.assertRaises(ModelUnavailable) as caught:
            client.complete([{'role': 'user', 'content': 'JSON'}])
        self.assertNotIn('sk-secret', str(caught.exception))


if __name__ == '__main__':
    unittest.main()
