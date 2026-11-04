"""Stop a complete task process tree; Windows Job Objects are lifecycle management, not sandboxing."""
import asyncio
import os
import signal
import sys
from pathlib import Path


def launch_command(argv):
    if os.name != 'nt':
        return argv
    # Windows venv python.exe is a redirector that can create its real process
    # before AssignProcessToJobObject runs. Use the base interpreter and hold
    # every task executable behind a one-byte gate until the job is attached.
    base_python = Path(sys.base_prefix) / 'python.exe'
    if not base_python.is_file():
        raise OSError('无法找到 Windows Python 主解释器')
    bootstrap = ('import os,subprocess,sys; '
                 'gate=os.read(0,1); '
                 'sys.exit(subprocess.call(sys.argv[1:]) if gate==b"G" else 125)')
    return [str(base_python), '-I', '-S', '-u', '-c', bootstrap, *argv]


async def release_process(process):
    if os.name == 'nt':
        process.stdin.write(b'G')
        await process.stdin.drain()


class ProcessTree:
    def __init__(self, process):
        self.process = process
        self.job = None
        if os.name != 'nt':
            return
        import ctypes as c
        from ctypes import wintypes as w
        class Basic(c.Structure):
            _fields_ = [('process_time', c.c_int64), ('job_time', c.c_int64), ('flags', w.DWORD),
                        ('min_ws', c.c_size_t), ('max_ws', c.c_size_t), ('process_limit', w.DWORD),
                        ('affinity', c.c_size_t), ('priority', w.DWORD), ('scheduling', w.DWORD)]
        class IO(c.Structure):
            _fields_ = [(name, c.c_uint64) for name in ('ro', 'wo', 'oo', 'rb', 'wb', 'ob')]
        class Extended(c.Structure):
            _fields_ = [('basic', Basic), ('io', IO), ('process_memory', c.c_size_t),
                        ('job_memory', c.c_size_t), ('peak_process', c.c_size_t), ('peak_job', c.c_size_t)]
        kernel = c.WinDLL('kernel32', use_last_error=True)
        for name, args, result in (
            ('CreateJobObjectW', [c.c_void_p, w.LPCWSTR], w.HANDLE),
            ('SetInformationJobObject', [w.HANDLE, c.c_int, c.c_void_p, w.DWORD], w.BOOL),
            ('OpenProcess', [w.DWORD, w.BOOL, w.DWORD], w.HANDLE),
            ('AssignProcessToJobObject', [w.HANDLE, w.HANDLE], w.BOOL),
            ('CloseHandle', [w.HANDLE], w.BOOL),
            ('TerminateJobObject', [w.HANDLE, w.UINT], w.BOOL),
            ('QueryInformationJobObject', [w.HANDLE, c.c_int, c.c_void_p, w.DWORD, c.c_void_p], w.BOOL),
            ('IsProcessInJob', [w.HANDLE, w.HANDLE, c.POINTER(w.BOOL)], w.BOOL),
            ('WaitForSingleObject', [w.HANDLE, w.DWORD], w.DWORD),
        ):
            fn = getattr(kernel, name)
            fn.argtypes, fn.restype = args, result
        self.kernel = kernel
        self.job = kernel.CreateJobObjectW(None, None)
        limits = Extended()
        limits.basic.flags = 0x2000  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        handle = kernel.OpenProcess(0x0100 | 0x0001, False, process.pid)
        try:
            if not self.job or not handle or not kernel.SetInformationJobObject(self.job, 9, c.byref(limits), c.sizeof(limits)) or not kernel.AssignProcessToJobObject(self.job, handle):
                raise OSError('Windows 无法接管任务子进程，禁止启动模型')
        except BaseException:
            self.close()
            process.kill()
            raise
        finally:
            if handle:
                kernel.CloseHandle(handle)

    def close(self):
        if self.job:
            self.kernel.TerminateJobObject(self.job, 1)
            self.kernel.CloseHandle(self.job)
            self.job = None

    async def stop(self):
        if os.name == 'nt':
            import ctypes as c
            from ctypes import wintypes as w
            handles = []
            try:
                # Retain handles before terminating the job: its PID list can
                # become empty while Windows is still releasing process I/O.
                capacity = 64
                while True:
                    class Pids(c.Structure):
                        _fields_ = [('assigned', w.DWORD), ('count', w.DWORD),
                                    ('pids', c.c_size_t * capacity)]
                    info = Pids()
                    if self.kernel.QueryInformationJobObject(self.job, 3, c.byref(info), c.sizeof(info), None):
                        break
                    if c.get_last_error() != 234 or capacity >= 65536:
                        raise OSError('无法确认 Windows 任务进程列表')
                    capacity *= 2
                for pid in info.pids[:info.count]:
                    handle = self.kernel.OpenProcess(0x100000 | 0x1000, False, pid)
                    if not handle:
                        if c.get_last_error() == 87:  # Already exited.
                            continue
                        raise OSError('无法等待 Windows 任务子进程')
                    handles.append(handle)
                    belongs = w.BOOL()
                    if not self.kernel.IsProcessInJob(handle, self.job, c.byref(belongs)):
                        raise OSError('无法核验 Windows 任务子进程')
                    if not belongs.value:  # PID was reused; never touch another task.
                        self.kernel.CloseHandle(handles.pop())
                if not self.kernel.TerminateJobObject(self.job, 1):
                    raise OSError('无法停止 Windows 任务进程组')
                async with asyncio.timeout(10):
                    for handle in handles:
                        while True:
                            state = self.kernel.WaitForSingleObject(handle, 0)
                            if state == 0:
                                break
                            if state != 258:
                                raise OSError('等待 Windows 任务子进程失败')
                            await asyncio.sleep(0.02)
            finally:
                self.close()
                for handle in handles:
                    self.kernel.CloseHandle(handle)
        else:
            try:
                os.killpg(self.process.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
        # wait() alone can return once returncode is set, before pipe transports
        # close on Windows. Drain stdout and close stdin before deleting files.
        async with asyncio.timeout(10):
            await self.process.communicate()
