"""Password and recovery helpers; answers are salted hashes, never returned to clients."""
import unicodedata
from . import db

QUESTIONS = [
    ('nickname', 'What was a childhood nickname only close friends used?'),
    ('teacher', 'What was the name of a teacher you remember well?'),
    ('trip', 'What name would you give a memorable childhood trip?'),
    ('friend', 'What nickname did you use for a childhood friend?'),
    ('concert', 'What was the first concert or event you remember attending?'),
]
DUMMY_HASH = '0' * 32 + ':' + '0' * 64


def validate_password(password):
    if len(password) < 12 or len(password) > 256:
        raise ValueError('Use 12 to 256 characters.')
    if len(set(password.casefold())) < 5 or password.casefold() in {
        'password123!', 'password1234', '123456789012', 'qwerty123456', 'abcdefghijkl',
    }:
        raise ValueError('Choose a less predictable password or a longer passphrase.')


def normalize_answer(answer):
    result = ' '.join(unicodedata.normalize('NFKC', answer).casefold().split())
    if len(result) < 4:
        raise ValueError('Use an answer with at least 4 characters.')
    return result


def set_password(conn, user_id, hashed, method, actor_id=None):
    conn.execute('UPDATE users SET password=? WHERE id=?', (hashed, user_id))
    conn.execute('DELETE FROM sessions WHERE user_id=?', (user_id,))
    import time
    conn.execute('INSERT INTO password_events VALUES(?,?,?,?,?)',
                 (db.uid(), user_id, actor_id, method, time.time()))
