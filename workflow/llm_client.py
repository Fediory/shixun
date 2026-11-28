"""OpenAI-compatible structured leave-event client.

The client uses only the Python standard library.  It is opt-in: without an
API key no network request is made and the parser continues with deterministic
input/clarifying questions.  No key or response is written to project state.
"""

import json
import os
import re
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen


class LLMUnavailableError(RuntimeError):
    """The configured model endpoint could not be reached or used."""


class LLMResponseError(ValueError):
    """The model returned a response that is not valid JSON data."""


class LLMConfig(object):
    """Environment-backed configuration for an OpenAI-compatible endpoint."""

    def __init__(self, api_key, base_url, model, timeout, max_tokens):
        self.api_key = api_key
        self.base_url = base_url.rstrip("/")
        self.model = model
        self.timeout = timeout
        self.max_tokens = max_tokens

    @classmethod
    def from_env(cls, environ=None):
        env = environ if environ is not None else os.environ
        api_key = (
            env.get("WORKFLOW_LLM_API_KEY")
            or env.get("OPENAI_API_KEY")
            or env.get("DEEPSEEK_API_KEY")
        )
        if not api_key:
            return None
        deepseek = not env.get("WORKFLOW_LLM_API_KEY") and not env.get("OPENAI_API_KEY")
        base_url = (
            env.get("WORKFLOW_LLM_BASE_URL")
            or env.get("OPENAI_BASE_URL")
            or env.get("DEEPSEEK_BASE_URL")
            or ("https://api.deepseek.com" if deepseek else "https://api.openai.com/v1")
        )
        model = (
            env.get("WORKFLOW_LLM_MODEL")
            or env.get("OPENAI_MODEL")
            or env.get("DEEPSEEK_MODEL")
            or ("deepseek-flash" if deepseek or "deepseek" in base_url else "gpt-4o-mini")
        )
        timeout_value = env.get("WORKFLOW_LLM_TIMEOUT_SECONDS")
        if timeout_value is None:
            timeout_value = env.get("DEEPSEEK_TIMEOUT", "30") if deepseek else "8"
        timeout = _positive_float(timeout_value, 30.0 if deepseek else 8.0)
        max_tokens = _positive_int(env.get("WORKFLOW_LLM_MAX_TOKENS", "300"), 300)
        return cls(api_key, base_url, model, timeout, max_tokens)


class OpenAICompatibleClient(object):
    """Small client for ``/chat/completions`` JSON extraction."""

    def __init__(self, config, opener=None):
        self.config = config
        self._opener = opener or urlopen

    def parse_leave_message(self, message, context=None):
        context = dict(context or {})
        directory = context.get("employees", context.get("employee_directory", []))
        system = (
            "Extract a staff leave request. Return JSON only with these keys: "
            "employee_id, date, start, end, reason, role. "
            "Do not guess missing employee/date/time fields; use null. "
            "start and end must be integer hours from 0 to 24."
        )
        user = json.dumps({
            "message": message,
            "today": context.get("today", context.get("current_date")),
            "employees": directory,
        }, ensure_ascii=False)
        payload = {
            "model": self.config.model,
            "messages": [
                {"role": "system", "content": system},
                {"role": "user", "content": user},
            ],
            "temperature": 0,
            "max_tokens": self.config.max_tokens,
            "response_format": {"type": "json_object"},
        }
        if "deepseek" in self.config.base_url or str(self.config.model).startswith("deepseek"):
            payload["thinking"] = {"type": "disabled"}
        response = self._request(payload)
        return _extract_json(response)

    def _request(self, payload):
        endpoint = self.config.base_url
        if not endpoint.endswith("/chat/completions"):
            endpoint += "/chat/completions"
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        request = Request(endpoint, data=body, method="POST")
        request.add_header("Content-Type", "application/json")
        request.add_header("Authorization", "Bearer " + self.config.api_key)
        try:
            with self._opener(request, timeout=self.config.timeout) as response:
                raw = response.read().decode("utf-8")
        except (HTTPError, URLError, TimeoutError, OSError) as exc:
            raise LLMUnavailableError("LLM request failed") from exc
        try:
            return json.loads(raw)
        except (TypeError, ValueError) as exc:
            raise LLMResponseError("LLM response is not JSON") from exc

    def complete_json(self, system, data, max_tokens=2400):
        payload = {
            "model": self.config.model,
            "messages": [{"role": "system", "content": system},
                         {"role": "user", "content": json.dumps(data, ensure_ascii=False)}],
            "temperature": 0,
            "max_tokens": max_tokens,
            "response_format": {"type": "json_object"},
        }
        if "deepseek" in self.config.base_url or str(self.config.model).startswith("deepseek"):
            payload["thinking"] = {"type": "disabled"}
        return _extract_json(self._request(payload))


def get_default_model_client(environ=None, opener=None):
    """Build the configured client, or return ``None`` when LLM is disabled."""

    config = LLMConfig.from_env(environ)
    return OpenAICompatibleClient(config, opener=opener) if config else None


def _extract_json(response):
    if not isinstance(response, dict):
        raise LLMResponseError("LLM response must be an object")
    choices = response.get("choices") or []
    if not choices or not isinstance(choices[0], dict):
        raise LLMResponseError("LLM response has no choices")
    message = choices[0].get("message", {})
    content = message.get("content") if isinstance(message, dict) else None
    if isinstance(content, dict):
        return content
    if not isinstance(content, str):
        raise LLMResponseError("LLM response has no message content")
    content = content.strip()
    fenced = re.match(r"^```(?:json)?\s*(.*?)\s*```$", content, re.I | re.S)
    if fenced:
        content = fenced.group(1)
    try:
        parsed = json.loads(content)
    except (TypeError, ValueError) as exc:
        raise LLMResponseError("LLM message content is not JSON") from exc
    if not isinstance(parsed, dict):
        raise LLMResponseError("LLM message content must be an object")
    return parsed


def _positive_float(value, default):
    try:
        parsed = float(value)
        return parsed if parsed > 0 else default
    except (TypeError, ValueError):
        return default


def _positive_int(value, default):
    try:
        parsed = int(value)
        return parsed if parsed > 0 else default
    except (TypeError, ValueError):
        return default
