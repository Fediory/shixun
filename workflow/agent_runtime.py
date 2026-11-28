"""Bounded tool-calling agent for Responses and Chat Completions providers."""
import json
import os
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from .llm_client import LLMConfig, LLMResponseError, LLMUnavailableError, _extract_json


def configured_agent(settings=None, model=None):
    settings = dict(os.environ if settings is None else settings)
    config = LLMConfig.from_env(settings)
    protocol = settings.get('WORKFLOW_LLM_WIRE_API', 'chat')
    if config is None:
        directory = Path(settings.get('SHIXUN_CODEX_CONFIG_DIR', str(Path.home() / '.codex')))
        try:
            try:
                import tomllib
            except ImportError:
                import toml as tomllib
            document = tomllib.loads((directory / 'config.toml').read_text())
            provider = document.get('model_providers', {}).get(document.get('model_provider'), {})
            auth = json.loads((directory / 'auth.json').read_text())
            key = settings.get(provider.get('env_key', '')) or auth.get('OPENAI_API_KEY')
            if key and provider.get('base_url'):
                config = LLMConfig(key, provider['base_url'], document.get('model', 'gpt-4.1'), 40, 3000)
                protocol = provider.get('wire_api', 'responses')
        except (OSError, ValueError, TypeError):
            return None
    if config is None:
        return None
    if model:
        config.model = model
    # This provider exposes non-GPT families through Chat Completions.
    if protocol == 'responses' and not config.model.startswith(('gpt-', 'o1', 'o3', 'o4')):
        protocol = 'chat'
    return SchedulingAgent(config, protocol)


class SchedulingAgent:
    def __init__(self, config, protocol='responses', opener=None):
        self.config = config
        self.protocol = protocol
        self.opener = opener or urlopen
        self.last_trace = []

    def _request(self, path, payload=None):
        base = self.config.base_url.removesuffix('/responses').removesuffix('/chat/completions')
        request = Request(base + path, data=json.dumps(payload, ensure_ascii=False).encode() if payload is not None else None,
                          headers={'Authorization': 'Bearer ' + self.config.api_key, 'Content-Type': 'application/json'})
        try:
            with self.opener(request, timeout=self.config.timeout) as response:
                return json.loads(response.read().decode())
        except HTTPError as error:
            raise LLMUnavailableError(f'模型服务返回 HTTP {error.code}') from None
        except (URLError, OSError, ValueError):
            raise LLMUnavailableError('模型服务暂不可用') from None

    def list_models(self):
        response = self._request('/models')
        return sorted({row['id'] for row in response.get('data', []) if isinstance(row, dict)
                       and isinstance(row.get('id'), str)})

    def complete_json(self, system, data):
        return self.run_agent(system, data, {})

    def run_agent(self, system, data, tools):
        self.last_trace = []
        instruction = system + '\n先调用所提供的查询工具获取事实，随后只输出最终 JSON。不得在最终 JSON 中返回思维链。'
        if self.protocol == 'responses':
            return self._responses(instruction, data, tools)
        return self._chat(instruction, data, tools)

    def _execute(self, name, arguments, tools):
        if name not in tools:
            return {'error': '未知工具'}
        try:
            values = json.loads(arguments) if isinstance(arguments, str) else arguments
            if not isinstance(values, dict):
                raise ValueError
            result = tools[name]['call'](**values)
        except (TypeError, ValueError, KeyError):
            result = {'error': '工具参数无效，请使用工具声明的字段'}
        self.last_trace.append(dict(tool=name, label=tools[name]['description'],
                                    ok=not (isinstance(result, dict) and 'error' in result)))
        return result

    def _responses(self, system, data, tools):
        inputs = [{'role': 'user', 'content': json.dumps(data, ensure_ascii=False)}]
        definitions = [dict(type='function', name=name, description=spec['description'],
                            parameters=spec['parameters'], strict=True) for name, spec in tools.items()]
        for step in range(4):
            payload = dict(model=self.config.model, instructions=system, input=inputs, store=False,
                           max_output_tokens=3000, text={'format': {'type': 'json_object'}})
            if self.config.model.startswith(('gpt-5', 'gpt-6', 'o1', 'o3', 'o4')):
                payload['reasoning'] = {'effort': 'low'}
            if definitions:
                payload.update(tools=definitions, tool_choice='required' if step == 0 else 'auto')
            response = self._request('/responses', payload)
            output = response.get('output', [])
            calls = [row for row in output if row.get('type') == 'function_call']
            if not calls:
                text = ''.join(part.get('text', '') for row in output if row.get('type') == 'message'
                               for part in row.get('content', []) if part.get('type') == 'output_text')
                return self._json(text)
            inputs.extend(output)
            for call in calls[:8]:
                result = self._execute(call.get('name'), call.get('arguments'), tools)
                inputs.append(dict(type='function_call_output', call_id=call['call_id'],
                                   output=json.dumps(result, ensure_ascii=False)))
            if len(calls) > 8:
                raise LLMResponseError('工具调用数量超出本次任务范围')
        raise LLMResponseError('本次智能体尚未形成可用结果')

    def _chat(self, system, data, tools):
        messages = [{'role': 'system', 'content': system},
                    {'role': 'user', 'content': json.dumps(data, ensure_ascii=False)}]
        definitions = [dict(type='function', function=dict(name=name, description=spec['description'],
                       parameters=spec['parameters'])) for name, spec in tools.items()]
        for step in range(4):
            payload = dict(model=self.config.model, messages=messages, max_tokens=3000,
                           response_format={'type': 'json_object'})
            if definitions:
                payload.update(tools=definitions, tool_choice='required' if step == 0 else 'auto')
            if 'deepseek' in self.config.model.lower():
                payload['thinking'] = {'type': 'disabled'}
            response = self._request('/chat/completions', payload)
            message = response.get('choices', [{}])[0].get('message', {})
            calls = message.get('tool_calls', [])
            if not calls:
                return _extract_json(response)
            messages.append(message)
            for call in calls[:8]:
                function = call.get('function', {})
                result = self._execute(function.get('name'), function.get('arguments'), tools)
                messages.append(dict(role='tool', tool_call_id=call['id'], content=json.dumps(result, ensure_ascii=False)))
            if len(calls) > 8:
                raise LLMResponseError('工具调用数量超出本次任务范围')
        raise LLMResponseError('本次智能体尚未形成可用结果')

    @staticmethod
    def _json(text):
        try:
            result = json.loads(text)
        except (ValueError, TypeError):
            raise LLMResponseError('智能体返回格式无效') from None
        if not isinstance(result, dict):
            raise LLMResponseError('智能体需要返回结构化结果')
        return result


def query_tool(description, callback, properties=None):
    properties = properties or {}
    return dict(description=description, call=callback,
                parameters=dict(type='object', properties=properties, required=list(properties), additionalProperties=False))
