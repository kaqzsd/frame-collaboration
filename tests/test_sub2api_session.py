import json
from uuid import uuid4

import pytest

from project_worker.isolation import IsolationError, Workspace
from project_worker.session import ProjectSession


@pytest.fixture
def run(tmp_path):
    root = tmp_path.resolve()
    owner, project = uuid4().hex, uuid4().hex

    def start(owner=owner, project=project):
        return Workspace(root, owner, project, uuid4().hex)

    return start


def rollout(workspace, tid=None, cwd=None):
    tid = tid or str(uuid4())
    rel = f'sessions/2026/11/29/rollout-2026-11-29T12-14-16-{tid}.jsonl'
    path = workspace.codex / rel
    path.parent.mkdir(exist_ok=True, parents=True)
    header = {'type': 'session_meta', 'payload': {'id': tid, 'cwd': str(cwd or workspace.work)}}
    path.write_bytes(json.dumps(header).encode() + b'\n{"type":"response_item"}\n')
    return {'id': tid, 'path': str(path)}, path


def test_new_and_resumed_runs_carry_only_the_bound_project_thread(run):
    first, second, other = run(), run(), run(project=uuid4().hex)
    s1, s2 = ProjectSession(first), ProjectSession(second)
    assert s1.restore() is None
    thread, source = rollout(first)
    s1.bind(thread)
    assert s1.restore() == {'threadId': thread['id'], 'path': str(source)}
    assert ProjectSession(other).restore() is None

    dest = second.codex / source.relative_to(first.codex)
    expected = {'threadId': thread['id'], 'path': str(dest)}
    assert s2.restore() == expected
    assert dest.read_bytes() == source.read_bytes()
    assert s2.restore() == expected   # retry after restoring but before binding
    s2.bind({'id': thread['id'], 'path': str(dest)}, expected=thread['id'])
    with dest.open('ab') as stream:
        stream.write(b'{"type":"turn_context"}\n')
    assert s2.restore() == expected   # retry the same run after binding
    s3 = ProjectSession(run())
    assert s3.restore()['threadId'] == thread['id']
    assert json.loads(s3.binding.read_bytes())['run_id'] == second.control.name


@pytest.mark.parametrize('corruption', ['bad_json', 'wrong_shape', 'invalid_run', 'unsafe_path', 'invalid_id',
                                        'no_rollout', 'broken_header', 'wrong_header_id', 'truncated_tail'])
def test_damaged_or_missing_session_never_starts_a_different_thread(run, corruption):
    s = ProjectSession(run())
    thread, source = rollout(s.workspace)
    s.bind(thread)
    state = json.loads(s.binding.read_bytes())
    if corruption in ('bad_json', 'wrong_shape'):
        s.binding.write_bytes(b'{' if corruption == 'bad_json' else b'[]')
    elif corruption == 'no_rollout':
        source.unlink()
    elif corruption == 'broken_header':
        source.write_bytes(b'{}x\n')
    elif corruption == 'truncated_tail':
        with source.open('ab') as stream:
            stream.write(b'{"type":')
    elif corruption == 'wrong_header_id':
        header = {'type': 'session_meta', 'payload': {'id': str(uuid4()), 'cwd': str(s.workspace.work)}}
        source.write_text(json.dumps(header))
    else:
        key, value = {'invalid_run': ('run_id', '../other'), 'unsafe_path': ('rollout', '../other.jsonl'),
                      'invalid_id': ('thread_id', 'not-a-uuid')}[corruption]
        state[key] = value
        s.binding.write_text(json.dumps(state))
    with pytest.raises(IsolationError, match='不可恢复'):
        ProjectSession(run()).restore()


def test_elsewhere_owned_rollout_or_copied_binding_is_rejected(run):
    a, b = ProjectSession(run()), ProjectSession(run(project=uuid4().hex))
    thread, source = rollout(a.workspace)
    a.bind(thread)
    b.binding.write_bytes(a.binding.read_bytes())
    with pytest.raises(IsolationError, match='不可恢复'):
        b.restore()
    assert not (b.workspace.codex / source.relative_to(a.workspace.codex)).exists()
    b.binding.unlink()
    foreign, _ = rollout(b.workspace, cwd=a.workspace.work)
    with pytest.raises(IsolationError, match='当前项目'):
        b.bind(foreign)
    assert not b.binding.exists()


def test_bad_returned_identity_or_new_id_keeps_prior_binding(run):
    s, other = ProjectSession(run()), run()
    thread, source = rollout(s.workspace)
    s.bind(thread)
    before = s.binding.read_bytes()
    unexpected, _ = rollout(s.workspace)
    foreign_path, _ = rollout(other, tid=thread['id'])
    for candidate, expected in [(unexpected, thread['id']), (unexpected, None), (foreign_path, thread['id']),
                                ({'id': thread['id'], 'path': str(source.parent / 'missing')}, thread['id'])]:
        with pytest.raises(IsolationError, match='当前项目'):
            s.bind(candidate, expected=expected)
    assert s.binding.read_bytes() == before


def test_existing_conflicting_rollout_is_preserved_on_retry(run):
    a, b = ProjectSession(run()), ProjectSession(run())
    thread, source = rollout(a.workspace)
    a.bind(thread)
    b.restore()
    dest = b.workspace.codex / source.relative_to(a.workspace.codex)
    dest.write_bytes(b'already modified')
    with pytest.raises(IsolationError, match='不可恢复'):
        b.restore()
    assert dest.read_bytes() == b'already modified'


def test_restoring_symlinked_source_fails_closed(run):
    s = ProjectSession(run())
    thread, source = rollout(s.workspace)
    s.bind(thread)
    moved = source.with_suffix('.old')
    source.rename(moved)
    source.symlink_to(moved)
    with pytest.raises(IsolationError):
        ProjectSession(run()).restore()


@pytest.mark.parametrize('known_path', [True, False])
def test_interrupted_fresh_turn_recovers_only_its_recorded_id(run, known_path):
    first, next_run = ProjectSession(run()), ProjectSession(run())
    thread, path = rollout(first.workspace)
    saved = path.read_bytes()
    path.unlink()
    start_reply = {**thread, 'path': thread['path'] if known_path else None}
    first.validate(start_reply)
    assert json.loads(first.binding.read_bytes())['pending'] is True
    _, unrelated = rollout(first.workspace)
    with pytest.raises(IsolationError, match='不可恢复'):
        next_run.restore()   # other threads cannot stand in for the recorded ID
    path.write_bytes(saved)
    assert next_run.restore()['threadId'] == thread['id']
    assert not (next_run.workspace.codex / unrelated.relative_to(first.workspace.codex)).exists()
    first.bind(start_reply)
    assert json.loads(first.binding.read_bytes())['rollout'] == path.relative_to(first.workspace.codex).as_posix()
    assert 'pending' not in json.loads(first.binding.read_bytes())


def test_lazy_start_with_ambiguous_id_fails_closed(run):
    s = ProjectSession(run())
    thread, path = rollout(s.workspace)
    s.validate({**thread, 'path': None})
    conflict = path.with_name(path.name.replace('12-14-16', '12-14-17'))
    conflict.write_bytes(path.read_bytes())
    with pytest.raises(IsolationError, match='不可恢复'):
        ProjectSession(run()).restore()


def test_wrong_id_on_resume_is_rejected_before_turn(run):
    first, resumed = ProjectSession(run()), ProjectSession(run())
    thread, _ = rollout(first.workspace)
    first.bind(thread)
    expected = resumed.restore()['threadId']
    other, _ = rollout(resumed.workspace)
    before = first.binding.read_bytes()
    with pytest.raises(IsolationError):
        resumed.validate(other, expected)
    assert first.binding.read_bytes() == before
    resumed.validate({'id': expected, 'path': None}, expected)
    assert json.loads(first.binding.read_bytes())['run_id'] == resumed.workspace.control.name
