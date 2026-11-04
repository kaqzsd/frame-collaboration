"""Offline, reversible reset of project collaboration only. Stop the site before calling."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import shutil
import sqlite3

TABLES = ('project_files', 'project_messages', 'projects', 'project_usage', 'project_grants',
          'project_pairings', 'project_invites', 'project_members', 'project_executors')


def rows(connection, tables):
    return {table: sorted(connection.execute(f'SELECT * FROM "{table}"').fetchall(), key=repr) for table in tables}


def digest_files(directory):
    result = {}
    for path in directory.iterdir():
        if path.is_symlink() or not path.is_file() or path.stat().st_nlink != 1:
            raise RuntimeError('Unexpected file in project storage; reset refused')
        result[path.name] = hashlib.sha256(path.read_bytes()).hexdigest()
    return result


def reset(data_dir, backup_dir):
    data, backup = Path(data_dir), Path(backup_dir)
    backup.mkdir(mode=0o700, parents=True, exist_ok=False)
    db = sqlite3.connect(data / 'platform.db')
    names = [r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'")]
    if not set(TABLES) <= set(names):
        raise RuntimeError('Missing project schema; reset refused')
    if db.execute('SELECT COUNT(*) FROM projects WHERE claim_active=1').fetchone()[0]:
        raise RuntimeError('An active task still holds a claim; stop and reconcile it before reset')
    original = rows(db, names)
    with sqlite3.connect(backup / 'platform.db') as destination:
        db.backup(destination)
    shutil.copyfile(backup / 'platform.db', backup / 'NEW-restore.db')
    with sqlite3.connect(backup / 'NEW-restore.db') as restored:
        if restored.execute('PRAGMA integrity_check').fetchone()[0] != 'ok' or rows(restored, names) != original:
            raise RuntimeError('Backup restore did not match')
    storage = data / 'project-files'
    if storage.is_symlink():
        raise RuntimeError('Unexpected storage link')
    storage.mkdir(exist_ok=True)
    file_hashes = digest_files(storage)
    shutil.copytree(storage, backup / 'NEW-restore-files')
    if digest_files(backup / 'NEW-restore-files') != file_hashes:
        raise RuntimeError('Files did not restore correctly')
    mode, uid, gid = storage.stat().st_mode & 0o777, storage.stat().st_uid, storage.stat().st_gid
    moved = False
    try:
        db.execute('PRAGMA foreign_keys=ON')
        db.execute('BEGIN IMMEDIATE')
        # App must remain stopped; also reject any change since the snapshot.
        if rows(db, names) != original:
            raise RuntimeError('Concurrent write detected')
        for table in TABLES:
            db.execute(f'DELETE FROM "{table}"')
        db.execute("DELETE FROM settings WHERE key LIKE 'projects.%'")
        db.execute("INSERT INTO settings(key,value) VALUES('projects.legacy_disabled','1')")
        storage.rename(backup / 'project-files')
        moved = True
        storage.mkdir(mode=mode)
        if hasattr(os, 'chown'):
            os.chown(storage, uid, gid)
        unaffected = [name for name in names if name not in TABLES and name != 'settings']
        if rows(db, unaffected) != {name: original[name] for name in unaffected}:
            raise RuntimeError('Unrelated data changed')
        expected_settings = sorted([r for r in original['settings'] if not r[0].startswith('projects.')] +
                                   [('projects.legacy_disabled', '1')], key=repr)
        if rows(db, ['settings'])['settings'] != expected_settings or db.execute('PRAGMA foreign_key_check').fetchall():
            raise RuntimeError('Post-reset validation failed')
        db.commit()
    except BaseException:
        db.rollback()
        if moved:
            if storage.exists():
                storage.rmdir()
            (backup / 'project-files').rename(storage)
        raise
    finally:
        db.close()
    result = {'scope': 'project-collaboration-only', 'result': 'reset',
              'removed_rows': {t: len(original[t]) for t in TABLES}, 'archived_files': len(file_hashes),
              'main_accounts_and_other_apps_preserved': True, 'database_and_files_new_restore_verified': True,
              'legacy_worker_disabled': True}
    (backup / 'receipt.json').write_text(json.dumps(result, indent=2) + '\n')
    return result


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--data-dir', type=Path, required=True)
    parser.add_argument('--backup-dir', type=Path, required=True)
    parser.add_argument('--confirm', choices=['RESET_PROJECT_COLLABORATION'], required=True)
    args = parser.parse_args()
    print(json.dumps(reset(args.data_dir, args.backup_dir), indent=2))
