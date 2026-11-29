"""Carry only this project's Codex rollout into the next per-run Codex home."""
import io
import json
import re
from pathlib import Path
from uuid import UUID

from .isolation import IsolationError, atomic_json, read_regular, safe_directory
from .native_files import checked, write_new


ROLLOUT_LIMIT = 64 * 1024 * 1024
RESTORE_ERROR = '此项目的 Codex 会话记录不可恢复，已停止续跑。'
BIND_ERROR = 'Codex 返回的会话身份或存储位置不符合当前项目。'


def check_thread_id(thread_id):
    if not isinstance(thread_id, str) or str(UUID(thread_id)) != thread_id:
        raise ValueError()


def rollout_path(home, relative, thread_id):
    path = Path(relative)
    check_thread_id(thread_id)
    pattern = r'sessions/[0-9]{4}/[0-9]{2}/[0-9]{2}/rollout-[0-9T:-]+-' + re.escape(thread_id) + r'\.jsonl'
    if not re.fullmatch(pattern, path.as_posix()):
        raise ValueError()
    return home / path


def find_rollout(home, thread_id):
    """A lazy thread can report path=null. Search only its run, by exact UUID."""
    check_thread_id(thread_id)
    directories = [checked(home / 'sessions', directory=True)]
    for component in (r'[0-9]{4}', r'[0-9]{2}', r'[0-9]{2}'):
        directories = [checked(entry, directory=True) for parent in directories for entry in parent.iterdir()
                       if re.fullmatch(component, entry.name)]
    matches = [path.relative_to(home) for directory in directories for path in directory.iterdir()
               if path.name.endswith(f'-{thread_id}.jsonl')]
    if len(matches) != 1:
        raise ValueError()
    return matches[0]


class ProjectSession:
    def __init__(self, workspace):
        self.workspace = workspace
        self.binding = workspace.project / 'sub2api-thread.json'

    def _state(self):
        try:
            state = json.loads(read_regular(self.binding, 2048))
            if not re.fullmatch(r'[0-9a-f]{32}', state['run_id']):
                raise ValueError()
            check_thread_id(state['thread_id'])
            if state['rollout'] is not None or state.get('pending') is not True:
                rollout_path(self.workspace.codex, state['rollout'], state['thread_id'])
            return state
        except FileNotFoundError:
            return None
        except (ValueError, KeyError, TypeError, AttributeError, OSError, RecursionError, IsolationError):
            raise IsolationError(RESTORE_ERROR) from None

    def _read_rollout(self, path, thread_id):
        data = read_regular(path, ROLLOUT_LIMIT)
        # Codex writes session_meta first. Check both the owning workspace and
        # the thread inside the file, independently of its directory and name.
        end = data.find(b'\n')
        header = json.loads(data if end < 0 else data[:end])
        meta = header['payload']
        if (header['type'] != 'session_meta' or meta['id'] != thread_id
                or Path(meta['cwd']) != self.workspace.work):
            raise ValueError()
        return data

    def restore(self):
        state = self._state()
        if state is None:
            return None
        try:
            run_id, relative, thread_id = state['run_id'], state['rollout'], state['thread_id']
            previous = self.workspace.root / 'runs' / run_id / 'codex'
            if relative is None:
                relative = find_rollout(previous, thread_id)
            source = rollout_path(previous, relative, thread_id)
            data = self._read_rollout(source, thread_id)
            # Only validate the full JSONL on restore, after the previous process stopped.
            rows = io.BytesIO(data)
            rows.readline()  # _read_rollout already checked the session metadata.
            for line in rows:
                if not isinstance(json.loads(line), dict):
                    raise ValueError()
            dest = rollout_path(self.workspace.codex, relative, thread_id)
            if dest != source:
                safe_directory(dest.parent)
                try:
                    write_new(dest, data)
                except FileExistsError:
                    if read_regular(dest, ROLLOUT_LIMIT) != data:
                        raise ValueError()
        except (ValueError, KeyError, TypeError, OSError, RecursionError, IsolationError):
            raise IsolationError(RESTORE_ERROR) from None
        return {'threadId': thread_id, 'path': str(dest)}

    def _record(self, thread, expected, *, pending):
        try:
            tid = thread['id']
            check_thread_id(tid)
            if expected is not None and tid != expected:
                raise ValueError()
            state = self._state()
            if state is not None and state['thread_id'] != tid:
                raise ValueError()
            relative = None
            if thread.get('path') is not None:
                relative = Path(thread['path']).relative_to(self.workspace.codex)
            elif expected is not None or not pending:
                relative = find_rollout(self.workspace.codex, tid)
            if relative is not None:
                path = rollout_path(self.workspace.codex, relative, tid)
                if not pending or expected is not None or path.exists():
                    self._read_rollout(path, tid)
                    pending = False
            record = {'thread_id': tid, 'run_id': self.workspace.control.name,
                      'rollout': relative.as_posix() if relative is not None else None}
            if pending:
                record['pending'] = True
            atomic_json(self.binding, record)
        except (ValueError, KeyError, TypeError, AttributeError, OSError, RecursionError, IsolationError):
            raise IsolationError(BIND_ERROR) from None

    def validate(self, thread, expected=None):
        """Record a verified ID before the turn, even if Codex has deferred creating its file."""
        self._record(thread, expected, pending=True)

    def bind(self, thread, expected=None):
        self._record(thread, expected, pending=False)
