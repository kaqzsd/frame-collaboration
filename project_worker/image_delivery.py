"""Collect completed built-in image results after the model process has stopped."""
import base64
import binascii
from pathlib import Path

from .failures import ExecutionFailure
from .isolation import read_regular
from .native_files import write_new

IMAGE_LIMIT = 10 * 1024 * 1024


def image_extension(data):
    if len(data) > IMAGE_LIMIT:
        raise ExecutionFailure('image_delivery')
    if len(data) >= 33 and data.startswith(b'\x89PNG\r\n\x1a\n') and data[12:16] == b'IHDR':
        return '.png'
    if len(data) >= 4 and data.startswith(b'\xff\xd8\xff') and data.endswith(b'\xff\xd9'):
        return '.jpg'
    if len(data) >= 20 and data[:4] == b'RIFF' and data[8:12] == b'WEBP' and int.from_bytes(data[4:8], 'little') == len(data) - 8:
        return '.webp'
    raise ExecutionFailure('image_delivery')


def collect_images(workspace, items):
    """Never follow a model-supplied path outside this round/project or any link."""
    if len(items) > 8:
        raise ExecutionFailure('image_delivery')
    delivered = []
    for index, item in enumerate(items, 1):
        data = None
        encoded = item.get('result')
        if isinstance(encoded, str) and encoded:
            if encoded.startswith('data:'):
                prefix, sep, encoded = encoded.partition(',')
                if not sep or prefix not in {'data:image/png;base64', 'data:image/jpeg;base64', 'data:image/webp;base64'}:
                    raise ExecutionFailure('image_delivery')
            if len(encoded) > 4 * ((IMAGE_LIMIT + 2) // 3):
                raise ExecutionFailure('image_delivery')
            try:
                data = base64.b64decode(encoded, validate=True)
            except (ValueError, binascii.Error):
                raise ExecutionFailure('image_delivery') from None
        elif item.get('savedPath'):
            path = Path(item['savedPath'])
            # Absolute normalization is lexical; read_regular independently rejects
            # symlinks, junctions, hardlinks and special files before reading.
            if '..' in path.parts or not path.is_absolute() or not any(
                path.is_relative_to(root) for root in (workspace.work, workspace.codex)
            ) or path.is_relative_to(workspace.inputs):
                raise ExecutionFailure('image_delivery')
            try:
                data = read_regular(path, IMAGE_LIMIT)
            except (OSError, RuntimeError):
                raise ExecutionFailure('image_delivery') from None
        if data is None:
            # A fileId alone is not an image file and must not be presented as one.
            raise ExecutionFailure('image_delivery')
        suffix = image_extension(data)
        path = workspace.output / f'生成图片-{workspace.control.name[:12]}-{index:02d}{suffix}'
        if path.exists():
            if read_regular(path, IMAGE_LIMIT) != data:
                raise ExecutionFailure('image_delivery')
        else:
            write_new(path, data)
        delivered.append(path.name)
    return delivered
