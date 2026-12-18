"""Run locally, never in the Vercel build command. Secrets come from an ignored env file."""
import argparse
from datetime import datetime, timezone
from getpass import getpass
import os
from pathlib import Path
import sqlite3
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('command', choices=['backup', 'doctor', 'init', 'verify', 'admin'])
    parser.add_argument('--env-file', type=Path)
    parser.add_argument('--source', type=Path, default=ROOT / '.local/jobhunt.sqlite')
    parser.add_argument('--email', help='Admin email; passwords are requested privately.')
    parser.add_argument('--timeout', type=int, default=120, help='Database read timeout in seconds (1-300; default: 120).')
    args = parser.parse_args()
    if not 1 <= args.timeout <= 300:
        parser.error('--timeout must be between 1 and 300 seconds')
    from app import db
    if args.command == 'backup':
        source = args.source.resolve(strict=True)
        out = ROOT / '.local/exports' / ('jobhunt-' + datetime.now(timezone.utc).strftime('%Y%m%d-%H%M%S') + '.sqlite')
        out.parent.mkdir(parents=True, exist_ok=True)
        with sqlite3.connect(source.as_uri() + '?mode=ro', uri=True) as local:
            if local.execute("SELECT 1 FROM runs WHERE status='running' LIMIT 1").fetchone():
                raise RuntimeError('Finish or cancel active searches before making a migration snapshot.')
            with sqlite3.connect(out) as target:
                local.backup(target)
                # New deployment requires a new login; do not transfer live browser sessions.
                target.execute('DELETE FROM sessions')
                target.execute('DELETE FROM limits')
        print('Upload this private SQLite snapshot to a new Turso libSQL database:')
        print(out)
        return
    if not args.env_file:
        raise RuntimeError('Pass --env-file .env.deploy containing the target Turso credentials.')
    from dotenv import load_dotenv
    if not args.env_file.is_file():
        raise RuntimeError('The deployment environment file does not exist.')
    load_dotenv(args.env_file, override=True)
    os.environ['JOBHUNT_DB_BACKEND'] = 'turso'
    os.environ['SEARCH_BACKEND'] = 'vercel'
    from app import runtime
    runtime.validate()
    os.environ['JOBHUNT_TURSO_TIMEOUT'] = str(args.timeout)
    print('Checking database connectivity and authentication...', flush=True)
    db.query('SELECT 1 AS connection_ok')
    print('Connection and read authentication passed. Credentials were not displayed.', flush=True)
    if args.command == 'doctor':
        # Read only: no migrations, private rows, or write-permission probes.
        exists = db.query("SELECT name FROM sqlite_master WHERE type='table' AND name='app_meta'")
        if exists:
            version = db.query("SELECT value FROM app_meta WHERE key='schema_version'")
            # Only print recognized schema values, never arbitrary database contents.
            value = str(version[0]['value']) if version else ''
            label = value if value in {'2', '3', '4', db.SCHEMA_VERSION} else 'unset or unrecognized'
            print('Schema marker: ' + label, flush=True)
        else:
            print('Schema marker: not initialized.', flush=True)
        print('Read-only check passed. Run init, then verify. Write permissions and full schema integrity are checked by those commands.', flush=True)
        return
    if args.command == 'init':
        print('Applying schema and public-job index migrations; keep this terminal open...', flush=True)
        db.init(interrupt_runs=False)
        db.check_schema()
        print(f'Turso schema version {db.SCHEMA_VERSION} is ready. Existing users, passwords, jobs and saved states were preserved.')
    elif args.command == 'verify':
        print('Verifying schema and aggregate integrity...', flush=True)
        db.check_schema()
        # Verify readiness and aggregate integrity without loading private records.
        tables=['users','agents','jobs','matches','runs','user_roles','employer_connections',
                'employer_submissions','account_recovery','password_events','source_health']
        for table in tables:
            count=db.query('SELECT count(*) AS n FROM '+table)[0]['n']
            print(table+': '+str(count)+' rows')
        total=db.query('SELECT count(*) AS n FROM jobs')[0]['n']
        # FTS virtual-table COUNT scans document bodies; its compact docsize
        # table has one row per indexed document with this default FTS5 schema.
        indexed=db.query('SELECT count(*) AS n FROM jobs_fts_docsize')[0]['n']
        if indexed!=total:raise RuntimeError('Full-text index count differs from public job rows; do not deploy until repaired.')
        if db.query('PRAGMA foreign_key_check'):raise RuntimeError('Database has foreign-key integrity errors; keep the backup and investigate.')
        # FTS integrity-check verifies postings and shadow-index consistency.
        db.execute("INSERT INTO jobs_fts(jobs_fts) VALUES('integrity-check')")
        print('Schema '+db.SCHEMA_VERSION+', FTS5 and foreign-key checks passed. No private row values were read or displayed.')
        print('Compare these aggregate counts with your pre-migration backup. This is not a byte-for-byte account-data comparison.')
    else:
        db.check_schema()
        email = (args.email or input('Admin email: ')).strip().lower()
        import re
        if not re.fullmatch(r'[^\s@]+@[^\s@]+\.[^\s@]+', email):
            raise RuntimeError('Enter a valid email address.')
        existing = db.query('SELECT id FROM users WHERE email=?', (email,))
        if existing:
            user_id = existing[0]['id']
        else:
            password, confirmation = getpass('New admin password: '), getpass('Confirm password: ')
            if len(password) < 12 or password != confirmation:
                raise RuntimeError('Use matching passwords of at least 12 characters.')
            import time
            user_id = db.uid()
            db.execute('INSERT INTO users VALUES(?,?,?,?,?)', (user_id, email, 'Administrator', db.password_hash(password), time.time()))
        db.execute("INSERT INTO user_roles VALUES(?,'admin') ON CONFLICT(user_id) DO UPDATE SET role='admin'", (user_id,))
        print('Administrator role configured. Existing account passwords were not changed.')


if __name__ == '__main__':
    try:
        main()
    except (RuntimeError, sqlite3.Error) as exc:
        print(str(exc), file=sys.stderr)
        sys.exit(1)
