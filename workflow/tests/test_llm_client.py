import json
import unittest
from unittest.mock import patch

from workflow.llm_client import LLMConfig, OpenAICompatibleClient, get_default_model_client
from workflow.parser import parse_leave_message


class FakeResponse(object):
    def __init__(self, payload):
        self.payload = json.dumps(payload).encode("utf-8")

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        return False

    def read(self):
        return self.payload


class LLMClientTests(unittest.TestCase):
    def test_config_reads_environment_without_committing_a_secret(self):
        config = LLMConfig.from_env({
            "WORKFLOW_LLM_API_KEY": "test-key",
            "WORKFLOW_LLM_BASE_URL": "https://example.test/v1",
            "WORKFLOW_LLM_MODEL": "test-model",
            "WORKFLOW_LLM_TIMEOUT_SECONDS": "3",
            "WORKFLOW_LLM_MAX_TOKENS": "123",
        })
        self.assertEqual(config.base_url, "https://example.test/v1")
        self.assertEqual(config.model, "test-model")
        self.assertEqual(config.timeout, 3.0)
        self.assertEqual(config.max_tokens, 123)
        self.assertIsNone(LLMConfig.from_env({}))

    def test_client_sends_json_request_and_parses_structured_response(self):
        calls = []

        def opener(request, timeout):
            calls.append((request, timeout))
            content = json.dumps({
                "employee_id": "E1",
                "date": "2026-11-29",
                "start": 7,
                "end": 11,
            })
            return FakeResponse({
                "choices": [{"message": {"content": content}}]
            })

        client = get_default_model_client({
            "WORKFLOW_LLM_API_KEY": "test-key",
            "WORKFLOW_LLM_BASE_URL": "https://example.test/v1",
            "WORKFLOW_LLM_MODEL": "test-model",
        }, opener=opener)
        parsed = client.parse_leave_message("E1 明天 7点到11点请假", {"today": "2026-11-28"})
        self.assertEqual(parsed["employee_id"], "E1")
        self.assertEqual(parsed["end"], 11)
        self.assertEqual(len(calls), 1)
        request, timeout = calls[0]
        self.assertEqual(timeout, 8.0)
        self.assertEqual(request.full_url, "https://example.test/v1/chat/completions")
        self.assertEqual(request.get_header("Authorization"), "Bearer test-key")
        body = json.loads(request.data.decode("utf-8"))
        self.assertEqual(body["model"], "test-model")
        self.assertEqual(body["temperature"], 0)

    def test_parser_uses_environment_client_when_text_needs_model(self):
        calls = []

        def opener(request, timeout):
            calls.append(request)
            return FakeResponse({
                "choices": [{"message": {"content": json.dumps({
                    "employee_id": "E1",
                    "date": "2026-11-29",
                    "start": 7,
                    "end": 11,
                })}}]
            })

        client = get_default_model_client({
            "WORKFLOW_LLM_API_KEY": "test-key",
            "WORKFLOW_LLM_BASE_URL": "https://example.test/v1",
        }, opener=opener)
        with patch("workflow.parser.get_default_model_client", return_value=client):
            response = parse_leave_message("明早请假", {
                "today": "2026-11-28",
                "employees": [{"id": "E1", "name": "小李"}],
            })
        self.assertTrue(response["ok"])
        self.assertEqual(response["fields"]["employee_id"], "E1")
        self.assertEqual(len(calls), 1)


if __name__ == "__main__":
    unittest.main()

