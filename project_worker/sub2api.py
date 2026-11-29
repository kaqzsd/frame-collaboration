"""Process-local Codex provider configuration for the collaboration worker."""
from dataclasses import dataclass, field
import json
import os
import re
from urllib.parse import urlsplit

import httpx

from .isolation import IsolationError
from .model_catalog import MODEL_ID


DEFAULT_BASE_URL = 'https://sub2api.zuichenji.cn/v1'
KEY_ENV = 'SUB2API_API_KEY'


@dataclass(frozen=True)
class Sub2API:
    base_url: str
    host: str
    _key: str = field(repr=False)

    @classmethod
    def from_env(cls):
        key = os.environ.get(KEY_ENV, '')
        if not key or not key.isascii() or not key.isprintable() or any(c.isspace() for c in key):
            raise IsolationError('请在执行端运行环境中配置有效的 SUB2API_API_KEY。')
        raw = os.environ.get('SUB2API_BASE_URL', DEFAULT_BASE_URL)
        invalid = 'SUB2API_BASE_URL 必须是 HTTPS API 根地址（443 端口），并且不含凭据、查询参数或片段。'
        if (not raw.isascii() or not raw.isprintable() or ' ' in raw or key in raw
                or any(c in raw for c in ('\\', '?', '#'))):
            raise IsolationError(invalid)
        try:
            url = urlsplit(raw)
            host, port = url.hostname, url.port
        except ValueError:
            raise IsolationError(invalid) from None
        if (url.scheme != 'https' or not host or url.username is not None or port not in (None, 443)
                or url.netloc.lower() not in {host, f'{host}:443'}
                or not re.fullmatch(r'[a-z0-9](?:[a-z0-9.-]*[a-z0-9])?', host)):
            raise IsolationError(invalid)
        path = url.path.rstrip('/') or '/v1'
        if (not re.fullmatch(r'(?:/[A-Za-z0-9._~-]+)+', path) or any(p in {'.', '..'} for p in path.split('/'))
                or path.endswith(('/keys', '/models', '/responses', '/chat/completions', '/messages'))):
            raise IsolationError(invalid)
        return cls(f'https://{host}{path}', host, key)

    def config_args(self) -> list[str]:
        settings = {
            'model_providers.sub2api.name': 'Sub2API',
            'model_providers.sub2api.base_url': self.base_url,
            'model_providers.sub2api.env_key': KEY_ENV,
            'model_providers.sub2api.wire_api': 'responses',
            'model_providers.sub2api.requires_openai_auth': False,
            'model_providers.sub2api.supports_websockets': False,
        }
        args = []
        for name, value in settings.items():
            args.extend(['-c', f'{name}={json.dumps(value)}'])
        return args

    def environment(self) -> dict[str, str]:
        return {KEY_ENV: self._key}

    async def models(self) -> set[str]:
        try:
            async with httpx.AsyncClient(timeout=15, follow_redirects=False, trust_env=False) as client:
                response = await client.get(f'{self.base_url}/models', headers={
                    'Authorization': f'Bearer {self._key}', 'Accept': 'application/json',
                })
            if response.status_code != 200:
                raise IsolationError(f'Sub2API 模型列表请求失败（HTTP {response.status_code}）。')
            payload = response.json()
        except (httpx.RequestError, OSError):
            raise IsolationError('连接 Sub2API 模型列表失败，请检查网关连接。') from None
        except (ValueError, UnicodeError):
            raise IsolationError('Sub2API 模型列表响应格式无效。') from None

        invalid = 'Sub2API 模型列表响应格式无效。'
        if (not isinstance(payload, dict) or payload.get('object', 'list') != 'list'
                or not isinstance(payload.get('data'), list)):
            raise IsolationError(invalid)
        available = set()
        for item in payload['data']:
            if not isinstance(item, dict):
                raise IsolationError(invalid)
            model = item.get('id')
            if not isinstance(model, str) or not MODEL_ID.fullmatch(model) or self._key in model:
                raise IsolationError(invalid)
            # Standard OpenAI listings can omit modality metadata entirely.
            if 'output_modalities' in item:
                modalities = item['output_modalities']
                if not isinstance(modalities, list) or not all(isinstance(m, str) for m in modalities):
                    raise IsolationError(invalid)
                if 'text' not in modalities:
                    continue
            available.add(model)
        return available
