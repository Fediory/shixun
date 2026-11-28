import json
import unittest
from workflow.agent_runtime import SchedulingAgent, query_tool
from workflow.llm_client import LLMConfig, LLMResponseError


class RuntimeTests(unittest.TestCase):
    def agent(self, protocol, responses):
        agent = SchedulingAgent(LLMConfig('test-key', 'https://example.invalid/v1', 'gpt-test', 1, 1000), protocol)
        self.requests = []
        def request(path, payload):
            self.requests.append((path, json.loads(json.dumps(payload))))
            return responses.pop(0)
        agent._request = request
        return agent

    def call(self, name='read_schedule', args='{}'):
        return dict(type='function_call', name=name, arguments=args, call_id='call1')

    def final(self, value='{"hours":2}'):
        return dict(output=[dict(type='message', content=[dict(type='output_text', text=value)])])

    def test_responses_executes_tool_and_passes_result(self):
        calls = []
        agent = self.agent('responses', [dict(output=[self.call()]), self.final()])
        tool = query_tool('读取班表', lambda: calls.append('read') or {'hours':2})
        result = agent.run_agent('Return JSON', {}, {'read_schedule':tool})
        self.assertEqual(result, {'hours':2})
        self.assertEqual(calls, ['read'])
        self.assertEqual(self.requests[0][1]['tool_choice'], 'required')
        self.assertEqual(json.loads(self.requests[1][1]['input'][-1]['output']), {'hours':2})
        self.assertFalse(self.requests[1][1]['store'])
        self.assertTrue(agent.last_trace[0]['ok'])

    def test_chat_executes_tool_and_passes_result(self):
        response = {'choices':[{'message':{'role':'assistant','content':None,'tool_calls':[
            {'id':'call1','type':'function','function':{'name':'read_schedule','arguments':'{}'}}]}}]}
        final = {'choices':[{'message':{'content':'{"hours":2}'}}]}
        agent = self.agent('chat', [response, final])
        self.assertEqual(agent.run_agent('JSON', {}, {'read_schedule':query_tool('读取班表', lambda:{'hours':2})}), {'hours':2})
        self.assertEqual(self.requests[1][1]['messages'][-1]['role'], 'tool')
        self.assertEqual(json.loads(self.requests[1][1]['messages'][-1]['content']), {'hours':2})

    def test_unknown_and_invalid_tools_do_not_execute(self):
        agent = self.agent('responses', [])
        calls = []
        tools = {'read_schedule':query_tool('读取班表', lambda: calls.append(1))}
        self.assertIn('error', agent._execute('write_schedule', '{}', tools))
        self.assertIn('error', agent._execute('read_schedule', '{"employee_id":"other"}', tools))
        self.assertIn('error', agent._execute('read_schedule', '[]', tools))
        self.assertEqual(calls, [])

    def test_invalid_final_output_rejected(self):
        for content in ('not json', '[]'):
            agent = self.agent('responses', [self.final(content)])
            with self.assertRaises(LLMResponseError):
                agent.run_agent('JSON', {}, {})

    def test_tool_loop_is_bounded(self):
        agent = self.agent('responses', [dict(output=[self.call()]) for _ in range(4)])
        with self.assertRaises(LLMResponseError):
            agent.run_agent('JSON', {}, {'read_schedule':query_tool('读取班表', lambda:{})})
        self.assertEqual(len(self.requests), 4)

if __name__ == '__main__':
    unittest.main()
