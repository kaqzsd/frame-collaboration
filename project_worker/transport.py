"""CONNECT-only allowlist proxy. No TLS interception or credentials in proxy logs."""
import asyncio
from contextlib import suppress
import re
import subprocess

ALLOWED_HOSTS = frozenset({'chatgpt.com', 'chat.openai.com', 'auth.openai.com'})


def system_proxy():
    text = subprocess.check_output(['/usr/sbin/scutil', '--proxy'], text=True, timeout=5)
    host = re.search(r'HTTPSProxy : (\S+)', text)
    port = re.search(r'HTTPSPort : (\d+)', text)
    enabled = re.search(r'HTTPSEnable : 1', text)
    if enabled and host and port:
        if host[1] not in {'127.0.0.1', 'localhost', '::1'}:
            raise RuntimeError('执行端仅支持现有的本机 HTTPS 代理')
        return host[1], int(port[1])
    return None


class Transport:
    def __init__(self, upstream=None):
        self.allowed_hosts = ALLOWED_HOSTS
        self.tunnel_counts = {}
        self.upstream = upstream
        self.connections = set()
        self.tasks = set()
        self.denied_hosts = set()
        self.server = None

    async def __aenter__(self):
        self.server = await asyncio.start_server(self.handle, '127.0.0.1', 0, limit=16384)
        self.port = self.server.sockets[0].getsockname()[1]
        return self

    async def __aexit__(self, *args):
        self.server.close()
        await self.server.wait_closed()
        for writer in list(self.connections):
            writer.close()
        for task in list(self.tasks):
            task.cancel()
        await asyncio.gather(*self.tasks, return_exceptions=True)

    async def handle(self, reader, writer):
        self.tasks.add(asyncio.current_task())
        self.connections.add(writer)
        remote = None
        try:
            header = await asyncio.wait_for(reader.readuntil(b'\r\n\r\n'), 10)
            first = header.split(b'\r\n', 1)[0].decode('ascii').split()
            if len(first) != 3 or first[0] != 'CONNECT' or first[2] not in {'HTTP/1.1', 'HTTP/1.0'}:
                raise ValueError()
            host, sep, port = first[1].rpartition(':')
            if not sep or port != '443' or host not in self.allowed_hosts:
                self.denied_hosts.add(host[:80])
                raise ValueError()
            target = self.upstream or (host, 443)
            rr, remote = await asyncio.wait_for(asyncio.open_connection(*target), 15)
            self.connections.add(remote)
            if self.upstream:
                remote.write(f'CONNECT {host}:443 HTTP/1.1\r\nHost: {host}:443\r\n\r\n'.encode())
                await remote.drain()
                reply = await asyncio.wait_for(rr.readuntil(b'\r\n\r\n'), 15)
                if b' 200 ' not in reply.split(b'\r\n', 1)[0]:
                    raise ValueError()
            self.tunnel_counts[host] = self.tunnel_counts.get(host, 0) + 1
            writer.write(b'HTTP/1.1 200 Connection Established\r\n\r\n')
            await writer.drain()

            async def copy(src, dst):
                while chunk := await src.read(65536):
                    dst.write(chunk)
                    await dst.drain()

            pumps = [asyncio.create_task(copy(reader, remote)), asyncio.create_task(copy(rr, writer))]
            try:
                await asyncio.wait(pumps, return_when=asyncio.FIRST_COMPLETED)
            finally:
                for p in pumps:
                    p.cancel()
                await asyncio.gather(*pumps, return_exceptions=True)
        except (ValueError, OSError, asyncio.TimeoutError, asyncio.IncompleteReadError, asyncio.LimitOverrunError):
            with suppress(OSError):
                writer.write(b'HTTP/1.1 403 Forbidden\r\nContent-Length: 0\r\n\r\n')
                await writer.drain()
        finally:
            for w in (writer, remote):
                if w:
                    self.connections.discard(w)
                    w.close()
            self.tasks.discard(asyncio.current_task())
