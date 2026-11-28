"""DeepSeek chat client. The key is read from the environment, never from source."""

import json
import os
import socket
import urllib.error
import urllib.request
from pathlib import Path

DEFAULT_BASE_URL = 'https://api.deepseek.com'
DEFAULT_MODEL = 'deepseek-flash'
_ROOT = Path(__file__).resolve().parents[1]


class ModelUnavailable(Exception):
    """The language model could not be called. Callers must not invent fields."""


def load_dotenv(path=None):
    """Load KEY=VALUE pairs without overriding variables already set in the process."""
    file_path = Path(path) if path else _ROOT / '.env'
    if not file_path.is_file():
        return
    for raw in file_path.read_text(encoding='utf-8').splitlines():
        line = raw.strip()
        if not line or line.startswith('#') or '=' not in line:
            continue
        key, value = line.split('=', 1)
        key = key.strip()
        value = value.strip().strip('"').strip("'")
        if key:
            os.environ.setdefault(key, value)


class DeepSeekClient(object):
    def __init__(self, api_key=None, base_url=None, model=None, timeout=None,
                 urlopen=None, load_env=True):
        if load_env:
            load_dotenv()
        self.api_key = os.environ.get('DEEPSEEK_API_KEY', '') if api_key is None else api_key
        self.base_url = base_url or os.environ.get('DEEPSEEK_BASE_URL') or DEFAULT_BASE_URL
        self.model = model or os.environ.get('DEEPSEEK_MODEL') or DEFAULT_MODEL
        self.timeout = _timeout(timeout)
        self.urlopen = urlopen or urllib.request.urlopen

    def complete(self, messages):
        if not isinstance(self.api_key, str) or not self.api_key.strip():
            raise ModelUnavailable('未配置 DEEPSEEK_API_KEY')
        try:
            return self._post(messages, json_mode=True)
        except _JsonModeRejected:
            return self._post(messages, json_mode=False)

    def _post(self, messages, json_mode):
        payload = {
            'model': self.model,
            'messages': messages,
            'thinking': {'type': 'disabled'},
            'max_tokens': 800,
        }
        if json_mode:
            payload['response_format'] = {'type': 'json_object'}
        body = json.dumps(payload, ensure_ascii=False).encode('utf-8')
        request = urllib.request.Request(
            _endpoint(self.base_url), data=body, method='POST',
            headers={
                'Authorization': 'Bearer %s' % self.api_key.strip(),
                'Content-Type': 'application/json',
            })
        try:
            with self.urlopen(request, timeout=self.timeout) as response:
                raw = response.read().decode('utf-8')
        except _JsonModeRejected:
            raise
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode('utf-8', errors='replace')
            if exc.code == 400 and json_mode and 'response_format' in detail:
                raise _JsonModeRejected()
            if exc.code in (401, 403):
                raise ModelUnavailable('DeepSeek 拒绝了密钥或没有访问权限')
            raise ModelUnavailable('DeepSeek 请求失败（HTTP %s）' % exc.code)
        except (socket.timeout, TimeoutError):
            raise ModelUnavailable('DeepSeek 请求超时')
        except urllib.error.URLError as exc:
            if isinstance(getattr(exc, 'reason', None), socket.timeout):
                raise ModelUnavailable('DeepSeek 请求超时')
            raise ModelUnavailable('DeepSeek 网络请求失败')
        try:
            parsed = json.loads(raw)
            content = parsed['choices'][0]['message'].get('content')
        except (KeyError, IndexError, TypeError, json.JSONDecodeError):
            raise ModelUnavailable('DeepSeek 返回了无法读取的内容')
        if not isinstance(content, str) or not content.strip():
            raise ModelUnavailable('DeepSeek 没有返回可用文本')
        return content


class _JsonModeRejected(Exception):
    pass


def _endpoint(base_url):
    base = (base_url or DEFAULT_BASE_URL).strip().rstrip('/')
    if base.endswith('/chat/completions'):
        return base
    return base + '/chat/completions'


def _timeout(value):
    if value is None:
        value = os.environ.get('DEEPSEEK_TIMEOUT', '')
    try:
        number = float(value) if value != '' and value is not None else 30.0
    except (TypeError, ValueError):
        return 30.0
    if number <= 0:
        return 30.0
    return number
