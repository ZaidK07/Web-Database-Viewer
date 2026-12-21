#!/usr/bin/env python3
"""Copy local Web Database Viewer data into the OS desktop app data folder.

Copies profiles.db, optional legacy JSON files (profiles.json, db_list.json),
and uploads/ (including sqlite/ and sqlite_registry.db) without deleting the
source files in the repo. Safe to run on Linux, macOS, and Windows.
"""
import argparse
import os
import shutil
import sqlite3
import sys
import tempfile
import time

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)

from services.paths import get_desktop_data_dir  # noqa: E402


def _backup_existing(path, timestamp, dry_run):
    backup_path = f'{path}.bak-{timestamp}'
    if not dry_run:
        shutil.copy2(path, backup_path)
    return backup_path


def _copy_sqlite_db(src, dst, overwrite, dry_run, timestamp, post_process=None):
    if os.path.exists(dst) and not overwrite:
        return 'skipped', None

    backup_path = None
    if os.path.exists(dst) and overwrite:
        backup_path = _backup_existing(dst, timestamp, dry_run)

    if dry_run:
        return ('overwrote' if backup_path else 'copied'), backup_path

    os.makedirs(os.path.dirname(dst), exist_ok=True)
    fd, tmp_path = tempfile.mkstemp(prefix='.migrate-', suffix='.db', dir=os.path.dirname(dst))
    os.close(fd)
    try:
        src_conn = sqlite3.connect(src)
        dst_conn = sqlite3.connect(tmp_path)
        try:
            src_conn.backup(dst_conn)
            if post_process is not None:
                post_process(dst_conn)
            dst_conn.commit()
        finally:
            dst_conn.close()
            src_conn.close()

        for sidecar in (f'{dst}-wal', f'{dst}-shm'):
            if os.path.exists(sidecar):
                os.remove(sidecar)
        os.replace(tmp_path, dst)
    except Exception:
        if os.path.exists(tmp_path):
            os.remove(tmp_path)
        raise

    return ('overwrote' if backup_path else 'copied'), backup_path


def _copy_regular_file(src, dst, overwrite, dry_run, timestamp):
    if os.path.exists(dst) and not overwrite:
        return 'skipped', None

    backup_path = None
    if os.path.exists(dst) and overwrite:
        backup_path = _backup_existing(dst, timestamp, dry_run)

    if not dry_run:
        os.makedirs(os.path.dirname(dst), exist_ok=True)
        shutil.copy2(src, dst)

    return ('overwrote' if backup_path else 'copied'), backup_path


def _rewrite_upload_paths(conn, src_upload_dir, dst_upload_dir):
    """Update uploaded_files.file_path entries that pointed inside source uploads/sqlite/."""
    src_prefix = os.path.abspath(src_upload_dir) + os.sep
    dst_root = os.path.abspath(dst_upload_dir)
    rewritten = 0

    has_table = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='uploaded_files'"
    ).fetchone()
    if not has_table:
        return 0

    rows = conn.execute('SELECT id, file_path FROM uploaded_files').fetchall()
    for file_id, file_path in rows:
        if not file_path:
            continue
        abs_path = os.path.abspath(file_path)
        if abs_path.startswith(src_prefix):
            rel = abs_path[len(src_prefix):]
            new_path = os.path.join(dst_root, rel)
            conn.execute('UPDATE uploaded_files SET file_path = ? WHERE id = ?', (new_path, file_id))
            rewritten += 1
    return rewritten


def migrate(source_dir, target_dir, overwrite=False, dry_run=False):
    source_dir = os.path.abspath(os.path.expanduser(source_dir))
    target_dir = os.path.abspath(os.path.expanduser(target_dir))

    if source_dir == target_dir:
        print(f'Source and target are the same directory: {source_dir}')
        return 0

    if not os.path.isdir(source_dir):
        print(f'Error: source directory does not exist: {source_dir}', file=sys.stderr)
        return 1

    timestamp = time.strftime('%Y%m%d-%H%M%S')
    prefix = '[dry-run] ' if dry_run else ''
    print(f'{prefix}Source: {source_dir}')
    print(f'{prefix}Target: {target_dir}')

    if not dry_run:
        os.makedirs(target_dir, exist_ok=True)

    found_any = False

    def report(label, status, backup_path=None):
        extra = f' (backup: {os.path.basename(backup_path)})' if backup_path else ''
        print(f'  {prefix}{status:9s} {label}{extra}')

    # 1. Main profiles + query history DB
    src_profiles_db = os.path.join(source_dir, 'profiles.db')
    if os.path.isfile(src_profiles_db):
        found_any = True
        status, backup = _copy_sqlite_db(
            src_profiles_db,
            os.path.join(target_dir, 'profiles.db'),
            overwrite=overwrite,
            dry_run=dry_run,
            timestamp=timestamp,
        )
        report('profiles.db', status, backup)

    # 2. Optional legacy JSON config files
    for name in ('profiles.json', 'db_list.json'):
        src_file = os.path.join(source_dir, name)
        if os.path.isfile(src_file):
            found_any = True
            status, backup = _copy_regular_file(
                src_file,
                os.path.join(target_dir, name),
                overwrite=overwrite,
                dry_run=dry_run,
                timestamp=timestamp,
            )
            report(name, status, backup)

    # 3. Uploaded SQLite files + registry DB
    src_upload_dir = os.path.join(source_dir, 'uploads', 'sqlite')
    dst_upload_dir = os.path.join(target_dir, 'uploads', 'sqlite')
    if os.path.isdir(src_upload_dir):
        for root, _, files in os.walk(src_upload_dir):
            for fname in sorted(files):
                found_any = True
                src_file = os.path.join(root, fname)
                rel = os.path.relpath(src_file, src_upload_dir)
                dst_file = os.path.join(dst_upload_dir, rel)
                status, backup = _copy_regular_file(
                    src_file,
                    dst_file,
                    overwrite=overwrite,
                    dry_run=dry_run,
                    timestamp=timestamp,
                )
                report(os.path.join('uploads', 'sqlite', rel), status, backup)

    src_registry_db = os.path.join(source_dir, 'uploads', 'sqlite_registry.db')
    if os.path.isfile(src_registry_db):
        found_any = True
        rewritten_count = [0]

        def post_process(conn):
            rewritten_count[0] = _rewrite_upload_paths(conn, src_upload_dir, dst_upload_dir)

        status, backup = _copy_sqlite_db(
            src_registry_db,
            os.path.join(target_dir, 'uploads', 'sqlite_registry.db'),
            overwrite=overwrite,
            dry_run=dry_run,
            timestamp=timestamp,
            post_process=post_process,
        )
        report('uploads/sqlite_registry.db', status, backup)
        if not dry_run and rewritten_count[0]:
            print(f'            updated {rewritten_count[0]} uploaded SQLite path(s) to target folder')

    if not found_any:
        print('No local data files found to copy.')
    elif not overwrite:
        print('Note: existing target files were skipped. Re-run with --overwrite to replace them (creates .bak copies).')

    return 0


def main():
    parser = argparse.ArgumentParser(
        description='Copy local repo data (profiles.db, uploads/) into the desktop app data folder.'
    )
    parser.add_argument('--source', default=REPO_ROOT, help='Source folder (default: repo root)')
    parser.add_argument(
        '--target',
        default=None,
        help='Target folder (default: OS desktop app data folder, or DB_VIEWER_DATA_DIR)',
    )
    parser.add_argument(
        '--overwrite',
        action='store_true',
        help='Replace existing files in the target folder (saves .bak-<timestamp> backups first)',
    )
    parser.add_argument(
        '--dry-run',
        action='store_true',
        help='Show what would be copied without modifying any files',
    )
    args = parser.parse_args()

    target = args.target if args.target else get_desktop_data_dir(create=False)
    raise SystemExit(migrate(args.source, target, overwrite=args.overwrite, dry_run=args.dry_run))


if __name__ == '__main__':
    main()
