"""Stable, public-safe failure codes. Never return raw subprocess or server errors."""
from .isolation import IsolationError

MESSAGES = {
    'response_timeout': '等待模型回复超时。本轮已停止，请检查提供方电脑的网络后重试。',
    'response_stream': '模型回复数据中断或格式异常。本轮已停止，请更新连接助手后重试。',
    'process_closed': '官方客户端在完成前退出。本轮已停止，请在连接助手中检查连接后重试。',
    'usage_limit': '当前 ChatGPT 订阅额度不足，请等待额度恢复或选择另一台已授权电脑。',
    'context_limit': '本项目对话超出模型上下文容量，请精简材料后重试。',
    'model_failed': '官方模型服务未完成本轮请求，请稍后重试。',
    'result_format': '已收到模型回复，但回复格式不符合网站交付要求，本轮未发布成果。',
    'input_validation': '本轮附件或工作目录检查未通过，未开始制作。请检查附件后重试。',
    'execution_validation': '本轮执行检查未通过，已停止进程。请在连接助手检查连接后重试。',
    'delivery_validation': '本轮成果未通过文件检查，未上传成果。请检查文件类型、大小和输出内容后重试。',
    'image_failed': '本轮图片生成未完成，未收到可交付图片。请稍后重试。',
    'image_delivery': '已收到图片生成结果，但图片文件未能安全保存，未发布不完整成果。',
}

class ExecutionFailure(IsolationError):
    def __init__(self, code):
        self.code = code if code in MESSAGES else 'execution_validation'
        super().__init__(MESSAGES[self.code])


def turn_failure(error):
    info = (error or {}).get('codexErrorInfo')
    # Structured enum only; error.message and additionalDetails may contain secrets.
    kind = info if isinstance(info, str) else next(iter(info), '') if isinstance(info, dict) else ''
    return ExecutionFailure({'usageLimitExceeded': 'usage_limit', 'contextWindowExceeded': 'context_limit',
        'responseStreamConnectionFailed': 'response_stream', 'responseStreamDisconnected': 'response_stream',
        'responseTooManyFailedAttempts': 'response_stream'}.get(kind, 'model_failed'))


def describe_failure(exc, stage):
    if isinstance(exc, ExecutionFailure):
        code = exc.code
    elif isinstance(exc, TimeoutError):
        code = 'response_timeout'
    else:
        code = {'input': 'input_validation', 'delivery': 'delivery_validation'}.get(stage, 'execution_validation')
    return {'code': code, 'stage': stage, 'message': MESSAGES[code]}
