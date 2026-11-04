"""Prepare source changes without modifying the target checkout or deploying."""
import argparse
import hashlib
import io
import json
from pathlib import Path, PurePosixPath
import tarfile

ROOT = Path(__file__).resolve().parents[1]
ALLOWED = {'remote_platform', 'project_worker', 'migrations', 'workflows', 'tests', 'distribution', 'web', 'tools'}
ROOT_FILES = {'pyproject.toml', 'constraints-tested.txt', 'THIRD-PARTY-NOTICES.txt'}
LOCAL_ONLY = {'web/src/main.tsx', 'web/src/standalone.css', 'tools/prepare_sync.py', 'tests/test_sync.py'}
BLOCKED = {'runtime', 'state', 'node_modules', 'dist', '.git', '.codex', '.ssh', '__pycache__'}
SUFFIXES = {'.py', '.tsx', '.ts', '.css', '.json', '.txt', '.toml', '.ps1', '.cs'}


def digest(data):
    return hashlib.sha256(data).hexdigest()


def safe_path(root, name):
    if not isinstance(name, str):
        raise ValueError('Invalid source path')
    p = PurePosixPath(name)
    if (not name or p.is_absolute() or '..' in p.parts or '\\' in name or ':' in name
            or str(p) != name or any(part.startswith('.') for part in p.parts)
            or BLOCKED.intersection(p.parts)
            or (p.parts[0] not in ALLOWED and name not in ROOT_FILES)
            or p.suffix not in SUFFIXES or name in LOCAL_ONLY):
        raise ValueError('Not a syncable source path: ' + name)
    out = root.joinpath(*p.parts)
    for part in [out, *out.parents]:
        if part == root:
            break
        if part.is_symlink():
            raise ValueError('Symlink refused: ' + name)
    return out


def prepare(source, target, output):
    source, target, output = source.resolve(), target.resolve(), output.resolve()
    if output == target or target in output.parents or output == source:
        raise ValueError('Output must not be inside the target checkout')
    if not (target / 'remote_platform/projects.py').is_file():
        raise ValueError('Expected the original platform source directory')
    manifest = json.loads((source / 'integration/source-map.json').read_text())
    if manifest['format'] != 1:
        raise ValueError('Unknown source-map format')
    changes, conflicts, destinations = [], [], set()
    for name, item in sorted(manifest['files'].items()):
        src, dst = safe_path(source, name), safe_path(target, item['platform_path'])
        if item['platform_path'] in destinations:
            raise ValueError('Duplicate destination')
        destinations.add(item['platform_path'])
        if not src.is_file():
            raise ValueError('Deletion requires manual review: ' + name)
        baseline = item['baseline_sha256']
        if baseline is not None and (len(baseline) != 64 or any(c not in '0123456789abcdef' for c in baseline)):
            raise ValueError('Invalid baseline: ' + name)
        data = src.read_bytes(); current = digest(data)
        if current == baseline:
            continue
        actual = digest(dst.read_bytes()) if dst.is_file() else None
        if actual == current:
            continue
        if actual != baseline:
            conflicts.append(name)
        changes.append({'source': name, 'target': item['platform_path'], 'before_sha256': actual,
                        'after_sha256': current, 'bytes': len(data)})
    for folder in ('remote_platform', 'project_worker', 'migrations', 'web/src'):
        for path in (source / folder).rglob('*'):
            name = path.relative_to(source).as_posix()
            if '__pycache__' in path.parts or not path.is_file() or path.suffix not in {'.py', '.ts', '.tsx', '.css'}:
                continue
            if name not in manifest['files'] and name not in LOCAL_ONLY:
                raise ValueError('New source file needs mapping: ' + name)
    if conflicts:
        raise ValueError('Target changed too; merge manually: ' + ', '.join(conflicts))
    output.mkdir(parents=True, exist_ok=False)
    with tarfile.open(output / 'candidate.tar.gz', 'w:gz') as archive:
        for change in changes:
            data = safe_path(source, change['source']).read_bytes()
            if digest(data) != change['after_sha256']:
                raise ValueError('Source changed during preparation')
            member = tarfile.TarInfo(change['target']);member.size = len(data);member.mode = 0o644
            archive.addfile(member, io.BytesIO(data))
    result = {'format': 1, 'target_modified': False, 'deployed': False, 'changes': changes,
              'archive_sha256': digest((output / 'candidate.tar.gz').read_bytes())}
    (output / 'manifest.json').write_text(json.dumps(result, ensure_ascii=False, indent=2) + '\n')
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--target-platform', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    result = prepare(ROOT, args.target_platform, args.output)
    print(json.dumps({'changed_files': len(result['changes']), 'target_modified': False,
                      'deployed': False, 'output': str(args.output)}, ensure_ascii=False))


if __name__ == '__main__':
    main()
