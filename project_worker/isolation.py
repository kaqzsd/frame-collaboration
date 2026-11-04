"""macOS process confinement. Refuse unsupported hosts; never fall back to an ordinary shell."""
import base64
import hashlib
import json
import os
from pathlib import Path
import platform
import re
import secrets
import stat
import subprocess
import time

CODEX = Path('/Applications/ChatGPT.app/Contents/Resources/codex-cli/CodexCLI.app/Contents/MacOS/codex')
ID = re.compile(r'^[a-f0-9-]{32,36}$')
DISABLED_FEATURES = (
    'apps', 'browser_use', 'computer_use', 'hooks', 'in_app_browser',
    'in_app_local_automation', 'memories', 'multi_agent', 'multi_agent_v2',
    'shell_snapshot', 'skill_search', 'skill_mcp_dependency_install',
    'respect_system_proxy', 'system_proxy_fallback',
)


class IsolationError(RuntimeError):
    pass


def atomic_json(path, data):
    tmp = path.with_name(path.name + '.' + secrets.token_hex(8) + '.tmp')
    with tmp.open('x', encoding='utf-8') as f:
        os.chmod(tmp, 0o600)
        json.dump(data, f, ensure_ascii=False)
        f.flush()
        os.fsync(f.fileno())
    tmp.replace(path)
    if os.name == 'nt':
        return
    fd = os.open(path.parent, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def safe_directory(path):
    """Every component must be a real directory, including already-existing components."""
    if os.name == 'nt':
        from .native_files import directory
        return directory(path)
    path = Path(os.path.abspath(path))
    fd = open_directory(path, create=True)
    try:
        os.fchmod(fd, 0o700)
    finally:
        os.close(fd)
    return path


def open_directory(path, create=False):
    """Resolve every component with O_NOFOLLOW; a model cannot redirect a trusted file operation."""
    path = Path(os.path.abspath(path))
    fd = os.open('/', os.O_RDONLY | os.O_DIRECTORY)
    try:
        for name in path.parts[1:]:
            if create:
                try:
                    os.mkdir(name, mode=0o700, dir_fd=fd)
                except FileExistsError:
                    pass
            child = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_DIRECTORY, dir_fd=fd)
            os.close(fd)
            fd = child
        return fd
    except OSError:
        os.close(fd)
        raise IsolationError('工作路径不是安全的普通目录，禁止跟随链接') from None


class Workspace:
    native = False
    turn_policy = {'type': 'externalSandbox', 'networkAccess': 'enabled'}

    def __init__(self, root, owner_id, project_id, run_id):
        if not all(ID.fullmatch(x) for x in (owner_id, project_id, run_id)):
            raise IsolationError('网站返回的项目身份无效')
        self.root = safe_directory(root)
        self.project = safe_directory(self.root / 'users' / owner_id / project_id)
        self.work = safe_directory(self.project / 'workspace')
        self.control = safe_directory(self.root / 'runs' / run_id)
        self.home = safe_directory(self.control / 'home')
        self.codex = safe_directory(self.control / 'codex')
        self.tmp = safe_directory(self.control / 'tmp')
        self.tool_tmp = safe_directory(self.work / '.tmp')
        self.output = safe_directory(self.work / 'output')
        self.inputs = safe_directory(self.work / 'inputs')
        self.proxy_port = None

    def environment(self):
        # Do not inherit OPENAI_*, app connector variables, SSH agent, shell rc, or the owner's HOME.
        env = {
            'HOME': str(self.home), 'CODEX_HOME': str(self.codex), 'TMPDIR': str(self.tmp),
            'CFFIXED_USER_HOME': str(self.home),
            'PATH': '/usr/bin:/bin:/usr/sbin:/sbin', 'SHELL': '/bin/sh',
            'LANG': 'en_US.UTF-8', 'LC_ALL': 'en_US.UTF-8',
            'RUST_LOG': 'error', 'NO_COLOR': '1',
            'SSL_CERT_FILE': '/private/etc/ssl/cert.pem',
        }
        if self.proxy_port:
            proxy = f'http://127.0.0.1:{self.proxy_port}'
            env.update({key: proxy for key in ('HTTP_PROXY', 'HTTPS_PROXY', 'http_proxy', 'https_proxy')})
        return env

    def profile(self, network=True):
        if platform.system() != 'Darwin' or not Path('/usr/bin/sandbox-exec').is_file():
            raise IsolationError('本执行器需要 macOS 系统隔离；不支持时停止，不降级运行')
        def q(p):
            return json.dumps(str(p), ensure_ascii=False)
        # No /Users, /Volumes, /tmp, /private/var/folders or general /Library access.
        read_dirs = ['/System/Library', '/System/iOSSupport/System/Library', '/usr', '/bin', '/sbin',
                     '/Library/Developer/CommandLineTools',
                     '/Library/Preferences', '/Library/Managed Preferences',
                     '/private/var/db/dyld', '/private/var/db/timezone',
                     '/private/etc/ssl', str(CODEX.parents[3])]
        read_files = ['/dev/null', '/dev/zero', '/dev/random', '/dev/urandom',
                      '/private/etc/localtime', '/private/etc/resolv.conf',
                      '/private/etc/hosts', '/private/etc/protocols',
                      '/private/etc/services', '/private/etc/passwd', '/private/etc/group']
        lines = ['(version 1)', '(deny default)',
                 '(allow process-exec process-fork)',
                 '(allow signal process-info* (target same-sandbox))', '(allow sysctl-read)',
                 '(allow system-mac-syscall (mac-policy-name "vnguard"))',
                 '(allow system-mac-syscall (require-all (mac-policy-name "Sandbox") (mac-syscall-number 67)))',
                 '(allow file-read-metadata file-test-existence)',
                 '(allow file-read* (literal "/"))',
                 '(allow file-read-data file-write-data (subpath "/dev/fd"))',
                 '(allow user-preference-read (preference-domain "com.openai.codex"))',
                 '(allow ipc-posix-shm-read-data (ipc-posix-name "apple.cfprefs.daemonv1"))',
                 f'(allow ipc-posix-shm-read-data (ipc-posix-name "apple.cfprefs.{os.getuid()}v1"))',
                 '(allow mach-lookup (local-name "com.apple.cfprefsd.agent"))',
                 '(allow file-write-data (literal "/dev/null"))']
        lines += [f'(allow file-read* (subpath {q(p)}))' for p in read_dirs]
        lines += [f'(allow file-map-executable (subpath {q(p)}))'
                  for p in [*read_dirs, self.work, self.control]]
        services = ('com.apple.system.opendirectoryd.libinfo', 'com.apple.system.logger',
                    'com.apple.logd', 'com.apple.secinitd', 'com.apple.trustd', 'com.apple.trustd.agent',
                    'com.apple.bsd.dirhelper', 'com.apple.system.notification_center',
                    'com.apple.SystemConfiguration.configd', 'com.apple.networkd',
                    'com.apple.SystemConfiguration.DNSConfiguration', 'com.apple.mDNSResponder',
                    'com.apple.cfprefsd.daemon', 'com.apple.cfprefsd.agent')
        lines += [f'(allow mach-lookup (global-name {q(s)}))' for s in services]
        lines += [f'(allow file-read* (literal {q(p)}))' for p in read_files]
        lines += [f'(allow file-read* file-write* (subpath {q(p)}))'
                  for p in (self.work, self.control)]
        # Existing login is read only, and contains no refresh token.
        lines += [f'(deny file-write* (literal {q(self.codex / "auth.json")}))']
        if network and self.proxy_port:
            # Only the controller's CONNECT allowlist, never the general system proxy.
            lines += [f'(allow network-outbound (remote tcp "localhost:{int(self.proxy_port)}"))']
        return '\n'.join(lines)

    def command(self, argv, network=True):
        return ['/usr/bin/sandbox-exec', '-p', self.profile(network),
                '/bin/sh', '-c', 'ulimit -c 0; ulimit -f 65536; exec "$@"', 'project-launcher',
                *map(str, argv)]

    def check_size(self):
        total = count = 0
        def scan(fd):
            nonlocal total, count
            for name in os.listdir(fd):
                try:
                    item = os.stat(name, dir_fd=fd, follow_symlinks=False)
                    count += 1
                    total += item.st_size
                    if count > 10000 or total > 200 * 1024 * 1024:
                        raise IsolationError('项目工作区超过容量限制，已停止执行')
                    if stat.S_ISDIR(item.st_mode):
                        sub = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_DIRECTORY, dir_fd=fd)
                        try:
                            scan(sub)
                        finally:
                            os.close(sub)
                except FileNotFoundError:
                    continue
        for directory in (self.work, self.control):
            fd = open_directory(directory)
            try:
                scan(fd)
            finally:
                os.close(fd)

    def preflight(self):
        """An OS-level test before any credential is staged or model started."""
        canary = self.root / 'isolation-canary'
        if not canary.exists():
            canary.write_text('private controller canary')
            canary.chmod(0o600)
        script = '''
set -eu
printf isolated > "$1/.probe"
test "$(cat "$1/.probe")" = isolated
if cat "$2" >/dev/null 2>&1; then exit 71; fi
if (printf changed > "$2") 2>/dev/null; then exit 72; fi
ln -sf "$2" "$1/.probe-link"
if cat "$1/.probe-link" >/dev/null 2>&1; then exit 73; fi
rm "$1/.probe" "$1/.probe-link"
'''
        result = subprocess.run(self.command(['/bin/sh', '-c', script, 'probe', self.work, canary], False),
                                env=self.environment(), cwd=self.work, capture_output=True, timeout=15)
        if result.returncode:
            raise IsolationError('系统隔离自检未通过，已禁止启动任务')

    def stage_auth(self, source):
        """Copy access/id tokens only. Never refresh or change the owner's credentials."""
        a = json.loads(Path(source).read_text())
        if a.get('auth_mode') != 'chatgpt' or a.get('OPENAI_API_KEY'):
            raise IsolationError('只允许 ChatGPT 订阅登录；API Key 登录被拒绝')
        t = a.get('tokens', {})
        try:
            claims = json.loads(base64.urlsafe_b64decode(t['access_token'].split('.')[1] + '==='))
            if claims['exp'] < time.time() + 1800:
                raise IsolationError('订阅登录即将过期，请先在自己的 Codex 更新登录')
            if not t['id_token'] or not t['account_id']:
                raise KeyError()
        except (ValueError, KeyError, IndexError):
            raise IsolationError('ChatGPT 登录状态无效') from None
        minimal = {'auth_mode': 'chatgpt', 'OPENAI_API_KEY': None,
                   'tokens': {k: t[k] for k in ('id_token', 'access_token', 'account_id')},
                   'last_refresh': time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime())}
        minimal['tokens']['refresh_token'] = ''
        atomic_json(self.codex / 'auth.json', minimal)

    def config_args(self):
        def q(v):
            return json.dumps(v, ensure_ascii=False)
        settings = {
            'forced_login_method': q('chatgpt'),
            'model_provider': q('openai'),
            'cli_auth_credentials_store': q('file'),
            'approval_policy': q('never'),
            'default_permissions': q('project'),
            'permissions.project.filesystem': (
                '{":minimal"="read", ' + q(str(self.work)) + '="write", '
                + q(str(self.control)) + '="deny"}'),
            'permissions.project.network.enabled': 'false',
            'memories.generate_memories': 'false',
            'memories.use_memories': 'false',
            'project_doc_max_bytes': '0',
            'web_search': q('disabled'),
            'shell_environment_policy.inherit': q('none'),
            'shell_environment_policy.experimental_use_profile': 'false',
            'shell_environment_policy.set': (
                '{HOME=' + q(str(self.work)) + ', TMPDIR=' + q(str(self.tool_tmp))
                + ', PATH="/usr/bin:/bin:/usr/sbin:/sbin", SHELL="/bin/sh"}'),
            'features.skip_host_skill_discovery': 'true',
            'projects': '{' + q(str(self.work)) + '={trust_level="untrusted"}}',
        }
        settings.update({f'features.{name}': 'false' for name in DISABLED_FEATURES})
        return [v for key, value in settings.items() for v in ('-c', f'{key}={value}')]


def read_regular(path, limit):
    """O_NOFOLLOW plus single-link and size guards; call only after the child is stopped."""
    if os.name == 'nt':
        from .native_files import read
        return read(path, limit)
    parent = open_directory(Path(path).parent)
    try:
        fd = os.open(Path(path).name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=parent)
    finally:
        os.close(parent)
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_size > limit:
            raise IsolationError('交付包含链接、特殊文件或超大文件')
        with os.fdopen(fd, 'rb', closefd=False) as stream:
            data = stream.read(limit + 1)
        if len(data) > limit:
            raise IsolationError('文件超过限制')
        return data
    finally:
        os.close(fd)


def fingerprint(path):
    return hashlib.sha256(read_regular(path, 10 * 1024 * 1024)).hexdigest()
