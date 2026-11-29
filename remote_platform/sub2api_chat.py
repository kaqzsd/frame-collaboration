"""Server-side text conversations with the site's Sub2API Responses endpoint."""
import asyncio
from contextlib import asynccontextmanager
import json
import re

import httpx


API_ROOT = 'https://sub2api.zuichenji.cn/v1'
STREAM_LIMIT = 2 * 1024 * 1024
EVENT_LIMIT = 16000
TEXT_LIMIT = 64 * 1024
REQUEST_SECONDS = 120
INVALID = 'Sub2API 返回了无效的响应。'


class Sub2APIError(RuntimeError):
    """Its message may be displayed to the user. Never include gateway bodies or credentials."""


@asynccontextmanager
async def _request(settings, endpoint, *, body=None):
    base = str(settings.sub2api_base_url).removesuffix('/')
    if base not in {API_ROOT, API_ROOT.replace('.cn/', '.cn:443/')}:
        raise Sub2APIError('Sub2API 地址配置无效。')
    secret = settings.sub2api_api_key
    key = secret.get_secret_value() if secret else ''
    model = settings.sub2api_model
    if not key or not key.isascii() or not key.isprintable() or any(ch.isspace() for ch in key):
        raise Sub2APIError('Sub2API 凭据尚未正确配置。')
    if not isinstance(model, str) or not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9._:/-]{0,127}', model) or key in model:
        raise Sub2APIError('Sub2API 模型尚未正确配置。')
    headers = {'Authorization': 'Bearer ' + key, 'Accept-Encoding': 'identity',
               'Accept': 'application/json' if body is None else 'text/event-stream'}
    try:
        async with asyncio.timeout(REQUEST_SECONDS):
            async with httpx.AsyncClient(trust_env=False, follow_redirects=False,
                                         timeout=httpx.Timeout(90, connect=10)) as client:
                async with client.stream('GET' if body is None else 'POST', f'{API_ROOT}/{endpoint}',
                                         headers=headers, json=body) as response:
                    if response.status_code != 200:
                        raise Sub2APIError(f'Sub2API 请求失败（HTTP {response.status_code}）。')
                    if response.headers.get('Content-Encoding', 'identity').lower() != 'identity':
                        raise Sub2APIError(INVALID)
                    yield response
    except (TimeoutError, httpx.TimeoutException):
        raise Sub2APIError('Sub2API 请求超时。') from None
    except (httpx.HTTPError, OSError):
        raise Sub2APIError('暂时无法连接 Sub2API。') from None
    except (ValueError, UnicodeError, RecursionError):
        raise Sub2APIError(INVALID) from None


async def _bounded_chunks(response):
    total = 0
    async for chunk in response.aiter_bytes():
        total += len(chunk)
        if total > STREAM_LIMIT:
            raise Sub2APIError('Sub2API 响应超出大小限制。')
        yield chunk


async def verify_model(settings) -> None:
    """Verify the configured model with the deployment key before accepting traffic."""
    async with _request(settings, 'models') as response:
        body = bytearray()
        async for chunk in _bounded_chunks(response):
            body.extend(chunk)
        payload = json.loads(body)
        if not isinstance(payload, dict) or not isinstance(payload.get('data'), list):
            raise Sub2APIError(INVALID)
        for item in payload['data']:
            if isinstance(item, dict) and item.get('id') == settings.sub2api_model:
                modalities = item.get('output_modalities', ['text'])
                if isinstance(modalities, list) and 'text' in modalities:
                    return
        raise Sub2APIError('当前 Sub2API 凭据的文本模型清单中没有配置的模型。')


async def _events(response):
    pending = bytearray()
    data = []
    name = ''
    count = 0
    ended_with_cr = False
    async for chunk in _bounded_chunks(response):
        if not chunk:
            continue
        # SSE permits LF, CR and CRLF; the two bytes of CRLF can arrive separately.
        if ended_with_cr and chunk.startswith(b'\n'):
            chunk = chunk[1:]
        ended_with_cr = chunk.endswith(b'\r')
        lines = chunk.replace(b'\r\n', b'\n').replace(b'\r', b'\n').split(b'\n')
        for raw in lines[:-1]:
            pending.extend(raw)
            line = pending.decode('utf-8')
            pending.clear()
            if not line:
                if data:
                    count += 1
                    if count > EVENT_LIMIT:
                        raise Sub2APIError('Sub2API 返回的事件数量超出限制。')
                    value = '\n'.join(data)
                    if value == '[DONE]':
                        return
                    event = json.loads(value)
                    if not isinstance(event, dict) or (name and event.get('type', name) != name):
                        raise Sub2APIError(INVALID)
                    yield name or event.get('type'), event
                data.clear()
                name = ''
            elif line.startswith('data:'):
                data.append(line[5:].removeprefix(' '))
            elif line.startswith('event:'):
                name = line[6:].strip()
        pending.extend(lines[-1])


def _final_text(event, deltas):
    terminal = event.get('response')
    if not isinstance(terminal, dict) or terminal.get('status') != 'completed':
        raise Sub2APIError(INVALID)
    output = terminal.get('output', [])
    if not isinstance(output, list):
        raise Sub2APIError(INVALID)
    parts = []
    for item in output:
        if not isinstance(item, dict):
            raise Sub2APIError(INVALID)
        if item.get('type') == 'message':
            if not isinstance(item.get('content'), list):
                raise Sub2APIError(INVALID)
            for content in item['content']:
                if not isinstance(content, dict):
                    raise Sub2APIError(INVALID)
                if content.get('type') == 'output_text':
                    if not isinstance(content.get('text'), str):
                        raise Sub2APIError(INVALID)
                    parts.append(content['text'])
    result = ''.join(parts or deltas).strip()
    if not result or len(result) > TEXT_LIMIT:
        raise Sub2APIError(INVALID)
    return result


async def request_reply(settings, messages) -> str:
    instructions = '根据当前对话回答用户的问题。'
    if messages and messages[0].get('role') in ('system', 'developer'):
        content = messages[0].get('content')
        if isinstance(content, list) and all(isinstance(p, dict) and p.get('type') == 'input_text'
                                             and isinstance(p.get('text'), str) for p in content):
            content = '\n'.join(p['text'] for p in content)
        if not isinstance(content, str) or not content.strip():
            raise Sub2APIError('对话指令格式无效。')
        instructions, messages = content, messages[1:]
    body = {'model': settings.sub2api_model, 'instructions': instructions,
            'input': messages, 'stream': True, 'store': False}
    async with _request(settings, 'responses', body=body) as response:
        if response.headers.get('Content-Type', '').split(';')[0].strip().lower() != 'text/event-stream':
            raise Sub2APIError(INVALID)
        deltas = []
        size = 0
        async for kind, event in _events(response):
            if kind in ('error', 'response.failed', 'response.incomplete'):
                raise Sub2APIError('Sub2API 未能完成本次回复。')
            if kind == 'response.output_text.delta':
                delta = event.get('delta')
                if not isinstance(delta, str):
                    raise Sub2APIError(INVALID)
                size += len(delta)
                if size > TEXT_LIMIT:
                    raise Sub2APIError('Sub2API 回复超出长度限制。')
                deltas.append(delta)
            if kind == 'response.completed':
                result = _final_text(event, deltas)
                if settings.sub2api_api_key.get_secret_value() in result:
                    raise Sub2APIError(INVALID)
                return result
        raise Sub2APIError('Sub2API 响应流在回复完成前结束。')
