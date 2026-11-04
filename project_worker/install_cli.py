"""Install a pinned official OpenAI native CLI only if no usable local CLI is found."""
import base64
import hashlib
import os
from pathlib import Path, PurePosixPath
import platform
import shutil
import tarfile
import tempfile
from uuid import uuid4

import httpx

from .desktop import data_home
from .isolation import IsolationError, atomic_json, safe_directory
from .native import NativeWorkspace, find_codex, validate_binary

VERSION = '0.166.0'
INTEGRITY = {
    'x64': 'NS8Ps5oG5r19pCrMCUXwUqOui6odnUIoBlQkrjCJ+h1k6KiwCzC/+mI9d3nSZCqFoVONPBTmqyq8NYq3YaFGyA==',
    'arm64': 'LWO1cyGlxbKgeUM7QJ1a6QMSsJi++3PqgIi6BmIUBoj/kzZqRIR69UDMQgeU/9izzJFYMSbwt++lHnUFyjQXlA==',
}


def install(home, arch):
    if arch not in INTEGRITY:
        raise IsolationError('仅支持 Windows x64 或 ARM64。')
    tools = safe_directory(home / 'tools')
    destination = tools / ('codex-' + VERSION + '-' + arch)
    if destination.exists():
        candidates = list(destination.glob('vendor/*/bin/codex.exe'))
        if len(candidates) == 1:
            validate_binary(candidates[0], NativeWorkspace(home / 'checks', uuid4().hex, uuid4().hex, uuid4().hex))
            return candidates[0]
        raise IsolationError('原 CLI 安装目录不完整，请保留现场并重新选择官方 CLI。')
    url = f'https://registry.npmjs.org/@openai/codex/-/codex-{VERSION}-win32-{arch}.tgz'
    print('正在下载官方 Codex 原生 CLI（首次可能需要几分钟），不会安装 WSL。', flush=True)
    with tempfile.TemporaryDirectory(prefix='codex-download-', dir=tools) as temporary:
        archive = Path(temporary) / 'official.tgz'
        checksum, compressed = hashlib.sha512(), 0
        with httpx.Client(trust_env=False, follow_redirects=False, timeout=120) as client:
            with client.stream('GET', url) as response, archive.open('xb') as output:
                response.raise_for_status()
                for chunk in response.iter_bytes():
                    compressed += len(chunk)
                    if compressed > 300 * 1024 * 1024:
                        raise IsolationError('官方下载大小异常，已停止。')
                    checksum.update(chunk); output.write(chunk)
        if checksum.digest() != base64.b64decode(INTEGRITY[arch]):
            raise IsolationError('官方 CLI 完整性校验未通过，未安装。')
        unpacked = Path(temporary) / 'unpacked'; unpacked.mkdir()
        total, count = 0, 0
        with tarfile.open(archive, 'r:gz') as source:
            for item in source:
                path = PurePosixPath(item.name)
                if path.is_absolute() or not path.parts or path.parts[0] != 'package' or '..' in path.parts or any(c in item.name for c in ('\\', ':', '\0')):
                    raise IsolationError('官方包路径检查未通过。')
                target = unpacked.joinpath(*path.parts[1:])
                if item.isdir():
                    target.mkdir(parents=True, exist_ok=True); continue
                if not item.isfile():
                    raise IsolationError('官方包包含不支持的链接类型。')
                total += item.size; count += 1
                if total > 600 * 1024 * 1024 or count > 200:
                    raise IsolationError('官方下载解包大小异常。')
                target.parent.mkdir(parents=True, exist_ok=True)
                with source.extractfile(item) as incoming, target.open('xb') as output:
                    shutil.copyfileobj(incoming, output)
        binaries = list(unpacked.glob('vendor/*/bin/codex.exe'))
        if len(binaries) != 1:
            raise IsolationError('官方包缺少唯一的 Codex 可执行文件。')
        relative = binaries[0].relative_to(unpacked)
        validate_binary(binaries[0], NativeWorkspace(home / 'checks', uuid4().hex, uuid4().hex, uuid4().hex))
        unpacked.rename(destination)
    return destination / relative


def main():
    home = data_home()
    try:
        binary = find_codex()
        validate_binary(binary, NativeWorkspace(home / 'checks', uuid4().hex, uuid4().hex, uuid4().hex))
        print('检测到可用的官方 Codex CLI，继续使用现有安装。')
    except IsolationError:
        machine = os.environ.get('PROCESSOR_ARCHITEW6432') or platform.machine()
        arch = {'amd64': 'x64', 'x86_64': 'x64', 'arm64': 'arm64', 'aarch64': 'arm64'}.get(machine.lower(), '')
        binary = install(home, arch)
    atomic_json(home / 'runtime.json', {'codex_path': str(binary)})
    print('Codex 环境已准备好。下一步在本机完成网站配对和本人订阅登录。')


if __name__ == '__main__':
    try:
        main()
    except Exception:
        print('CLI 准备失败。请检查网络，或安装官方 Codex CLI 后重试；未修改桌面应用、登录或系统服务。')
        raise SystemExit(1)
