"""Explicit native mode. Separate state and memories, without OS access restrictions."""
import os
from pathlib import Path
import shutil
import subprocess

from .isolation import CODEX, IsolationError, Workspace
from . import native_files


def network_config_args():
    # The standalone CLI defaults to ignoring Windows' proxy, unlike the desktop app.
    # Read the owner's existing setting for this process only; never change the registry.
    return ['-c', 'features.respect_system_proxy=true'] if os.name == 'nt' else []


def find_codex(explicit=None):
    candidates = [Path(explicit)] if explicit else []
    if not explicit:
        if os.name == 'nt':
            import json
            local = os.environ.get('LOCALAPPDATA')
            if local:
                for name in ('runtime.json', 'connection.json'):
                    metadata = Path(local) / 'FrameStudioWorker' / name
                    try:
                        from .isolation import read_regular
                        path = json.loads(read_regular(metadata, 4096)).get('codex_path')
                        if path:
                            candidates.append(Path(path))
                    except (OSError, ValueError):
                        pass
            for key in ('APPDATA', 'LOCALAPPDATA'):
                base = os.environ.get(key)
                if base:
                    candidates += list(Path(base).glob('npm/node_modules/@openai/codex*/**/codex.exe'))
            command = shutil.which('codex')
            if command:
                path = Path(command)
                if path.suffix.lower() == '.exe':
                    candidates.append(path)
                else:
                    candidates += list(path.parent.glob('node_modules/@openai/codex*/**/codex.exe'))
            # Reuse the official desktop app's bundled executable when available; do not read its state.
            powershell = Path(os.environ.get('SYSTEMROOT', r'C:\Windows')) / 'System32/WindowsPowerShell/v1.0/powershell.exe'
            if powershell.is_file():
                try:
                    import json
                    result = subprocess.run([str(powershell), '-NoProfile', '-NonInteractive', '-Command',
                        '@(Get-AppxPackage -Name "*OpenAI*" | Select-Object -ExpandProperty InstallLocation) | ConvertTo-Json -Compress'],
                        capture_output=True, text=True, timeout=15)
                    locations = json.loads(result.stdout) if result.returncode == 0 and result.stdout.strip() else []
                    if isinstance(locations, str):
                        locations = [locations]
                    for location in locations:
                        base = Path(location)
                        candidates += [base / 'app/resources/codex.exe', base / 'resources/codex.exe']
                except (OSError, ValueError, subprocess.TimeoutExpired):
                    pass
            local = os.environ.get('LOCALAPPDATA')
            if local:
                for app in ('Codex', 'ChatGPT'):
                    candidates.append(Path(local) / 'Programs' / app / 'resources/codex.exe')
        else:
            command = shutil.which('codex')
            candidates += [Path(command)] if command else [CODEX]
    for path in candidates:
        if path.is_file() and (os.name != 'nt' or path.suffix.lower() == '.exe'):
            return path.absolute()
    raise IsolationError('找不到 Codex 程序。请安装官方 Codex CLI，或在配置时填写 codex.exe 的完整路径。')


class NativeWorkspace(Workspace):
    native = True
    turn_policy = {'type': 'dangerFullAccess'}

    def environment(self):
        # Keep Windows runtime paths, but never inherit API keys, connector tokens or SSH agents.
        env = {k: v for k, v in os.environ.items() if k.upper() in {
            'SYSTEMROOT', 'WINDIR', 'COMSPEC', 'PATHEXT', 'PATH', 'NUMBER_OF_PROCESSORS',
            'PROCESSOR_ARCHITECTURE', 'LANG', 'LC_ALL',
            'SYSTEMDRIVE', 'PROGRAMDATA', 'ALLUSERSPROFILE',
        }}
        env.update({'HOME': str(self.home), 'USERPROFILE': str(self.home),
                    'CODEX_HOME': str(self.codex), 'TMPDIR': str(self.tmp),
                    'TEMP': str(self.tmp), 'TMP': str(self.tmp),
                    'APPDATA': str(self.home / 'AppData' / 'Roaming'),
                    'LOCALAPPDATA': str(self.home / 'AppData' / 'Local'),
                    'NO_COLOR': '1', 'RUST_LOG': 'error'})
        return env

    def command(self, argv, network=True):
        return list(map(str, argv))

    def preflight(self):
        for path in (self.root, self.work, self.control, self.codex, self.inputs, self.output):
            native_files.checked(path, directory=True)
        # Check working paths, not confinement. Native mode deliberately has no sandbox.
        import secrets
        probe = self.tmp / ('probe-' + secrets.token_hex(12))
        native_files.write_new(probe, b'working-directory-check')
        try:
            if native_files.read(probe, 64) != b'working-directory-check':
                raise IsolationError('工作目录检查失败')
        finally:
            probe.unlink(missing_ok=True)

    def check_size(self):
        total = count = 0
        def walk(path):
            nonlocal total, count
            native_files.checked(path, directory=True)
            for item in path.iterdir():
                try:
                    native_files.checked(item)
                    info = item.stat()
                    count += 1
                    total += info.st_size
                    if count > 10000 or total > 200 * 1024 * 1024:
                        raise IsolationError('项目工作目录超出容量')
                    if item.is_dir():
                        walk(item)
                except FileNotFoundError:
                    continue
        for path in (self.work, self.control):
            walk(path)

    def config_args(self):
        import json
        original = super().config_args()
        settings = dict(x.split('=', 1) for x in original[1::2])
        for key in list(settings):
            if key.startswith('permissions.') or key in {'default_permissions', 'features.respect_system_proxy', 'features.system_proxy_fallback'}:
                del settings[key]
        settings['sandbox_mode'] = json.dumps('danger-full-access')
        settings['web_search'] = json.dumps('live')
        env = self.environment()
        env.update({'HOME': str(self.work), 'USERPROFILE': str(self.work), 'TMPDIR': str(self.tool_tmp),
                    'TEMP': str(self.tool_tmp), 'TMP': str(self.tool_tmp)})
        settings['shell_environment_policy.set'] = '{' + ','.join(
            json.dumps(k) + '=' + json.dumps(v) for k, v in env.items()) + '}'
        return [v for key, value in settings.items() for v in ('-c', f'{key}={value}')] + network_config_args()


def validate_binary(binary, workspace):
    """Offline startup/config check before claiming a task. Never print raw config or credentials."""
    workspace.preflight()
    try:
        flags = subprocess.run([str(binary), 'app-server', '--help'], env=workspace.environment(),
                               capture_output=True, timeout=20)
    except OSError:
        raise IsolationError('无法启动所选 Codex 程序。WindowsApps 内程序可能不允许从 SSH 启动；'
                             '请使用官方独立 CLI，不要修改桌面应用目录权限。') from None
    if flags.returncode or b'--strict-config' not in flags.stdout or b'--print-startup-config' not in flags.stdout:
        raise IsolationError('此 Codex 版本不支持所需配置检查，请更新官方 Codex CLI 后重新检查。')
    result = subprocess.run([str(binary), 'app-server', '--strict-config', '--print-startup-config',
                             *workspace.config_args()], env=workspace.environment(), cwd=workspace.work,
                            capture_output=True, timeout=25)
    if result.returncode:
        raise IsolationError('此 Codex 版本未通过独立配置检查，任务未领取；请更新后重试。')
