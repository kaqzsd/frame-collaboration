"""Portable file checks for the explicitly unsandboxed runner, not a security boundary."""
import os
from pathlib import Path
import stat


def check_name(name):
    from .isolation import IsolationError
    stem = name.split('.')[0].upper()
    if (not name or name in {'.', '..'} or name.endswith((' ', '.'))
            or any(c in '<>:"/\\|?*' or ord(c) < 32 for c in name)
            or stem in {'CON', 'PRN', 'AUX', 'NUL', *(f'COM{i}' for i in range(10)), *(f'LPT{i}' for i in range(10))}):
        raise IsolationError('文件名不能在 Windows 安全保存，请重命名后重试')


def checked(path, *, directory=False):
    from .isolation import IsolationError
    path = Path(os.path.abspath(path))
    for item in [*reversed(path.parents), path]:
        info = item.lstat()
        if stat.S_ISLNK(info.st_mode) or getattr(info, 'st_file_attributes', 0) & 0x400:
            raise IsolationError('不允许符号链接、目录联接或其他重解析点')
        if (item != path or directory) and not stat.S_ISDIR(info.st_mode):
            raise IsolationError('工作路径不是普通目录')
    return path


def directory(path):
    path = Path(os.path.abspath(path))
    for item in [*reversed(path.parents), path]:
        if not item.exists():
            # On Windows, Python's 0700 ACL uses OWNER RIGHTS. Elevated setup
            # can make Administrators the owner and exclude the same user's
            # normal token. Inherit the installer's private, SID-specific ACL.
            if os.name == 'nt':
                item.mkdir()
            else:
                item.mkdir(mode=0o700)
        checked(item, directory=True)
    return path


def read(path, limit):
    from .isolation import IsolationError
    path = checked(path)
    with path.open('rb') as stream:
        info = os.fstat(stream.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_size > limit:
            raise IsolationError('文件包含链接、特殊文件或超出容量')
        data = stream.read(limit + 1)
    if len(data) > limit:
        raise IsolationError('文件超过容量')
    return data


def write_new(path, payload):
    checked(path.parent, directory=True)
    check_name(path.name)
    with path.open('xb') as stream:
        stream.write(payload)
        stream.flush()
        os.fsync(stream.fileno())


def archive(directory):
    import io
    import zipfile
    from .isolation import IsolationError
    output = io.BytesIO()
    count = total = 0
    with zipfile.ZipFile(output, 'w', zipfile.ZIP_DEFLATED) as z:
        def walk(path, depth=0):
            nonlocal count, total
            if depth > 12:
                raise IsolationError('交付目录层级过深')
            checked(path, directory=True)
            for item in sorted(path.iterdir()):
                check_name(item.name)
                checked(item)
                if item.is_dir():
                    walk(item, depth + 1)
                else:
                    data = read(item, 10 * 1024 * 1024)
                    count += 1
                    total += len(data)
                    if count > 500 or total > 30 * 1024 * 1024:
                        raise IsolationError('交付文件超出容量')
                    z.writestr(item.relative_to(directory).as_posix(), data)
        walk(Path(directory))
    payload = output.getvalue()
    if not count or len(payload) > 10 * 1024 * 1024:
        raise IsolationError('没有可交付文件，或压缩包超过 10 MB')
    return payload
