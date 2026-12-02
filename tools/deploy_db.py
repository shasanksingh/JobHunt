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
    parser.add_argument('command', choices=['backup', 'init', 'verify', 'admin'])
    parser.add_argument('--env-file', type=Path)
    parser.add_argument('--source', type=Path, default=ROOT / '.local/jobhunt.sqlite')
    parser.add_argument('--email', help='Admin email; passwords are requested privately.')
    args = parser.parse_args()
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
    if args.command == 'init':
        db.init(interrupt_runs=False)
        db.check_schema()
        print(f'Turso schema version {db.SCHEMA_VERSION} is ready. Existing users, passwords, jobs and saved states were preserved.')
    elif args.command == 'verify':
        db.check_schema()
        source = args.source.resolve(strict=True)
        tables = ['users', 'agents', 'jobs', 'matches', 'runs', 'user_roles', 'employer_connections', 'employer_submissions']
        with sqlite3.connect(source.as_uri() + '?mode=ro', uri=True) as local:
            local.row_factory = sqlite3.Row
            for table in tables:
                if not local.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)).fetchone():
                    continue
                expected = [dict(r) for r in local.execute('SELECT * FROM ' + table)]
                actual = db.query('SELECT * FROM ' + table)
                # Schema initialization intentionally removes old execution-duration fields.
                if table == 'runs':
                    import json
                    for row in expected:
                        row['summary'] = db.encode(db.strip_execution_metrics(json.loads(row['summary'])))
                canonical = lambda rows: sorted(db.encode({k:r[k] for k in sorted(r)}) for r in rows)
                if canonical(expected) != canonical(actual):
                    raise RuntimeError('Migration comparison failed for ' + table + '. Keep the original snapshot; do not switch production yet.')
                print(table + ': preserved (' + str(len(expected)) + ')')
        print('Migration verified. Sign in again on the deployed domain.')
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
