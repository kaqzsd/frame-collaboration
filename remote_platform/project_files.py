"""Private individual downloads for legacy worker delivery bundles."""
import io
import re
import stat
import zipfile
from pathlib import PurePosixPath
from PIL import Image

LIMIT = 10 * 1024 * 1024
BUNDLE = re.compile(r'项目成果-v\d+\.zip\Z')


def entries(path):
    with zipfile.ZipFile(path) as archive:
        result = []
        total = 0
        names = set()
        for item in archive.infolist():
            name = item.filename
            parts = PurePosixPath(name).parts
            mode = item.external_attr >> 16
            if (not name or name.startswith('/') or '\\' in name or ':' in name
                    or '..' in parts or any(ord(c) < 32 for c in name)
                    or stat.S_ISLNK(mode) or item.flag_bits & 1 or name in names):
                raise ValueError('Invalid delivery member')
            names.add(name)
            if item.is_dir():
                continue
            if stat.S_IFMT(mode) not in (0, stat.S_IFREG) or item.file_size > LIMIT:
                raise ValueError('Invalid delivery member')
            total += item.file_size
            if total > 30 * 1024 * 1024 or len(result) >= 500:
                raise ValueError('Delivery too large')
            result.append((name, item.file_size))
        return result


def member_bytes(path, member):
    if member not in dict(entries(path)):
        raise ValueError('Unknown delivery member')
    with zipfile.ZipFile(path) as archive, archive.open(member) as stream:
        data = stream.read(LIMIT + 1)
        if len(data) > LIMIT:
            raise ValueError('Delivery too large')
        return data


def image_mime(data):
    try:
        with Image.open(io.BytesIO(data)) as im:
            if im.width * im.height > 40_000_000:
                return None
            fmt = im.format
            im.verify()
        return {'PNG': 'image/png', 'JPEG': 'image/jpeg', 'WEBP': 'image/webp', 'GIF': 'image/gif'}.get(fmt)
    except (OSError, ValueError, Image.DecompressionBombError):
        return None
