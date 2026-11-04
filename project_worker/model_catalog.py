"""Only publish model identifiers and labels, never account data or server config."""
import re

from .isolation import IsolationError

MODEL_ID = re.compile(r'[A-Za-z0-9][A-Za-z0-9._:/-]{0,99}')
EFFORT_ID = re.compile(r'[a-z][a-z0-9_-]{0,31}')


async def discover_models(request):
    choices, cursor, seen = [], None, set()
    for _ in range(10):
        result = await request('model/list', {'limit': 100, 'includeHidden': False, **({'cursor': cursor} if cursor else {})})
        for item in result.get('data', []):
            model = item.get('model') or item.get('id')
            if item.get('hidden') or not isinstance(model, str) or not MODEL_ID.fullmatch(model):
                continue
            if model not in {c['id'] for c in choices}:
                choice = {'id': model, 'name': str(item.get('displayName') or model)[:100],
                          'default': bool(item.get('isDefault'))}
                efforts = list(dict.fromkeys(x['reasoningEffort'] for x in item.get('supportedReasoningEfforts', [])
                    if isinstance(x, dict) and isinstance(x.get('reasoningEffort'), str) and EFFORT_ID.fullmatch(x['reasoningEffort'])))
                if len(efforts) > 20:
                    raise IsolationError('模型推理强度列表超出可验证范围。')
                if efforts:
                    choice['reasoning_efforts'] = efforts
                    default = item.get('defaultReasoningEffort')
                    choice['default_reasoning_effort'] = default if default in efforts else None
                choices.append(choice)
        cursor = result.get('nextCursor')
        if not cursor:
            if len(choices) > 100 or sum(c['default'] for c in choices) > 1:
                raise IsolationError('模型列表超出可验证范围，请更新官方客户端后重试。')
            return choices
        if cursor in seen:
            break
        seen.add(cursor)
    raise IsolationError('模型列表读取未完成，请检查网络后重试。')
