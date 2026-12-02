"""Reset an existing cloud account password from a private local terminal."""
import argparse
import getpass
import os
from pathlib import Path
import sqlite3
import sys
import warnings

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


def reset_password(email, password):
    from app import db
    if len(password) < 12:
        raise RuntimeError('Use a password with at least 12 characters.')
    hashed = db.password_hash(password)
    with db.connection() as conn:
        row = conn.execute('SELECT id FROM users WHERE email=?', (email.strip().lower(),)).fetchone()
        if not row:
            raise RuntimeError('Account not found. No changes made.')
        conn.execute('UPDATE users SET password=? WHERE id=?', (hashed, row['id']))
        conn.execute('DELETE FROM sessions WHERE user_id=?', (row['id'],))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--env-file', type=Path, required=True)
    parser.add_argument('--email', required=True)
    args = parser.parse_args()
    if not args.env_file.is_file():
        raise RuntimeError('Deployment environment file does not exist.')
    from dotenv import dotenv_values
    values = dotenv_values(args.env_file)
    for key in ('TURSO_DATABASE_URL', 'TURSO_AUTH_TOKEN'):
        if not values.get(key):
            raise RuntimeError('Deployment file must contain both Turso credentials.')
        os.environ[key] = values[key]
    os.environ['JOBHUNT_DB_BACKEND'] = 'turso'
    from app import db
    db.check_schema()
    email = args.email.strip().lower()
    if not db.query('SELECT id FROM users WHERE email=?', (email,)):
        raise RuntimeError('Account not found in the selected Turso database.')
    print('Resetting the existing cloud account: ' + email)
    with warnings.catch_warnings():
        warnings.simplefilter('error', getpass.GetPassWarning)
        password = getpass.getpass('New password (at least 12 characters): ')
        confirmation = getpass.getpass('Confirm new password: ')
    if password != confirmation:
        raise RuntimeError('Passwords do not match. No changes made.')
    reset_password(email, password)
    print('Password reset. Existing sessions signed out; account data and roles preserved.')


if __name__ == '__main__':
    try:
        main()
    except getpass.GetPassWarning:
        print('Run this command in a local interactive terminal with hidden password input.', file=sys.stderr)
        sys.exit(1)
    except (RuntimeError, sqlite3.Error):
        print('Reset failed. Check the account email, database credentials, schema and password requirements. If a connection failed during saving, try signing in with the new password first.', file=sys.stderr)
        sys.exit(1)
    except (KeyboardInterrupt, EOFError):
        print('Reset cancelled.', file=sys.stderr)
        sys.exit(1)
