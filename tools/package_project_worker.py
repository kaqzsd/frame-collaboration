"""Build a source-only Windows bundle from an explicit allowlist. Never traverse runtime/state."""
import argparse
import hashlib
import json
from pathlib import Path
import zipfile

ROOT = Path(__file__).resolve().parents[1]
MODULES = ('__init__.py', '__main__.py', 'isolation.py', 'failures.py', 'image_delivery.py', 'executor.py', 'transport.py', 'worker.py',
           'native.py', 'native_files.py', 'processes.py', 'desktop.py', 'install_cli.py', 'selftest.py', 'local_demo.py', 'model_catalog.py', 'gui_bridge.py', 'session.py', 'sub2api.py')


def build(output, gui_exe=None):
    files = {'project_worker/' + name: (ROOT / 'project_worker' / name).read_bytes() for name in MODULES}
    for name in ('Install.ps1', 'Update.ps1', 'requirements.txt', 'requirements-test.txt', 'README.txt'):
        files[name] = (ROOT / 'distribution' / 'windows' / name).read_bytes()
    # Windows PowerShell 5.1 needs a BOM to decode Chinese source correctly.
    for name in ('Install.ps1', 'Update.ps1'):
        files[name] = files[name].decode('utf-8-sig').encode('utf-8-sig')
    # The optional demo imports this exact local website code; never include runtime databases or configs.
    server_modules = ('__init__.py', 'app.py', 'config.py', 'database.py', 'models.py', 'schema_v1.py', 'service.py',
                      'workflows.py', 'shopping.py', 'pangdonglai_catalog.py', 'projects.py', 'project_models.py', 'project_hosts.py', 'project_files.py', 'accounts.py',
                      'direct_replies.py', 'sub2api_chat.py')
    for name in server_modules:
        files['remote_platform/' + name] = (ROOT / 'remote_platform' / name).read_bytes()
    migrations = ('0001_initial.py', '0002_generation_parameters.py', '0003_invited_accounts.py',
                  '0004_upscale_media.py', '0005_reference_images.py', '0006_shopping_requests.py',
                  '0007_projects.py', '0008_project_executors.py', '0009_project_hosts.py', '0010_private_models.py', '0011_reasoning_effort.py',
                  '0012_project_execution_mode.py')
    files['migrations/env.py'] = (ROOT / 'migrations/env.py').read_bytes()
    for name in migrations:
        files['migrations/versions/' + name] = (ROOT / 'migrations/versions' / name).read_bytes()
    for name in ('h3-t2v.json', 'h3-i2v.json', 'h3-r2v.json', 'vosr2-image.json', 'vosr2-video.json'):
        files['workflows/' + name] = (ROOT / 'workflows' / name).read_bytes()
    actions = {'02-configure.cmd': 'desktop configure', '03-login.cmd': 'desktop login',
               '04-check.cmd': 'desktop check', '05-start.cmd': 'desktop run --until-stopped', '06-selftest.cmd': 'selftest'}
    files['00-connect.cmd'] = (
        '@echo off\r\ncd /d "%~dp0"\r\n'
        'powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0Install.ps1"\r\n'
        'if errorlevel 1 (pause & exit /b 1)\r\n'
        '".venv\\Scripts\\python.exe" -m project_worker.desktop setup\r\npause\r\n'
    ).encode('ascii')
    files['01-install.cmd'] = b'@echo off\r\ncd /d "%~dp0"\r\npowershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0Install.ps1"\r\npause\r\n'
    for name, action in actions.items():
        files[name] = ('@echo off\r\ncd /d "%~dp0"\r\n'
                       'if not exist ".venv\\Scripts\\python.exe" (echo Run 01-install.cmd first. & pause & exit /b 1)\r\n'
                       f'".venv\\Scripts\\python.exe" -m project_worker.{action}\r\npause\r\n').encode('ascii')
    files['07-subscription-test.cmd'] = (
        '@echo off\r\ncd /d "%~dp0"\r\n'
        'if not exist ".venv\\Scripts\\python.exe" (echo Run 01-install.cmd first. & pause & exit /b 1)\r\n'
        'echo This test uses your signed-in ChatGPT subscription for up to TWO small rounds. No production website is used.\r\n'
        'choice /C YN /N /M "Start subscription test? [Y/N] "\r\nif errorlevel 2 exit /b 0\r\n'
        '".venv\\Scripts\\python.exe" -m pip install --disable-pip-version-check -r requirements-test.txt\r\n'
        'if errorlevel 1 (pause & exit /b 1)\r\n'
        '".venv\\Scripts\\python.exe" -m project_worker.local_demo --execute-subscription-test\r\npause\r\n'
    ).encode('ascii')
    if gui_exe:
        binary = Path(gui_exe).read_bytes()
        if not binary.startswith(b'MZ') or len(binary) < 10000:
            raise ValueError('Expected the native Windows GUI executable')
        files['帧间连接助手.exe'] = binary
        files['ConnectionAssistant.cs'] = (ROOT / 'distribution/windows/ConnectionAssistant.cs').read_bytes()
        files['使用说明.txt'] = (ROOT / 'distribution/windows/GUI-README.txt').read_bytes()
        files['README.txt'] = files['使用说明.txt']
        # English filenames remain as compatibility entry points; none opens an interactive console flow.
        gui_actions = {'00-connect.cmd': '', '01-install.cmd': 'install', '02-configure.cmd': '',
                       '03-login.cmd': 'login', '04-check.cmd': 'check', '05-start.cmd': 'run', '06-selftest.cmd': 'selftest',
                       '打开连接助手.cmd': '', '安装环境（右键管理员运行）.cmd': 'install', '连接网站.cmd': '',
                       '登录ChatGPT.cmd': 'login', '检查连接.cmd': 'check', '开始接单.cmd': 'run', '离线自检.cmd': 'selftest'}
        del files['07-subscription-test.cmd']
        files['更新现有助手.cmd'] = ('@echo off\r\ncd /d "%~dp0"\r\npowershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0Update.ps1"\r\nif errorlevel 1 pause\r\n').encode('utf-8')
        for name, action in gui_actions.items():
            suffix = ' --' + action if action else ''
            files[name] = ('@echo off\r\ncd /d "%~dp0"\r\nstart "" "%~dp0帧间连接助手.exe"' + suffix + '\r\n').encode('utf-8')
    for name in list(files):
        if name.endswith('.cmd'):
            files[name] = files[name].replace(b'@echo off\r\n', b'@echo off\r\nchcp 65001 >nul\r\nset PYTHONUTF8=1\r\n', 1)
    manifest = {'format': 1, 'mode': 'windows-native', 'contains_credentials': False,
                'files': {name: hashlib.sha256(data).hexdigest() for name, data in sorted(files.items())}}
    files['manifest.json'] = json.dumps(manifest, indent=2).encode()
    output = Path(output)
    output.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(output, 'w', zipfile.ZIP_DEFLATED) as z:
        for name, data in sorted(files.items()):
            z.writestr(name, data)
    with zipfile.ZipFile(output) as z:
        assert z.testzip() is None
        for name, sha in manifest['files'].items():
            assert hashlib.sha256(z.read(name)).hexdigest() == sha
    return {'archive': output.name, 'files': len(files), 'bytes': output.stat().st_size,
            'sha256': hashlib.sha256(output.read_bytes()).hexdigest(), 'contains_credentials': False}


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--gui-exe', type=Path, help='Exact Windows-built ConnectionAssistant executable')
    args = parser.parse_args()
    print(json.dumps(build(args.output, args.gui_exe), indent=2))
