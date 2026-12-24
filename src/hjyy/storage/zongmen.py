"""Sect name reservation shared by all characters. server-only draft.

errcode.ERR_ZONGMEN_NAME_DUPLICATION (209801) shows that names are unique. The per-server scope is
an inference. Both functions run on a caller's connection; claim_name is called from the character's
commit transaction, so a failed claim also rolls back the diamonds and the sect.
"""
import sqlite3

SCHEMA = '''
CREATE TABLE IF NOT EXISTS zongmen_names (
    hostnum INTEGER NOT NULL,
    name TEXT NOT NULL,
    character BLOB NOT NULL UNIQUE,
    PRIMARY KEY (hostnum, name)
);
'''


class NameTaken(Exception):
    pass


def name_taken(db, hostnum, name, character):
    """Precheck for a reply. claim_name stays the authority."""
    return db.execute('SELECT 1 FROM zongmen_names WHERE hostnum=? AND name=? AND character<>?',
                      (hostnum, name, character)).fetchone() is not None


def claim_name(db, hostnum, character, name):
    """Insert, or move this character's single reservation to a new name."""
    try:
        db.execute('''INSERT INTO zongmen_names(hostnum, name, character) VALUES (?,?,?)
            ON CONFLICT(character) DO UPDATE SET hostnum=excluded.hostnum, name=excluded.name''',
                   (hostnum, name, character))
    except sqlite3.IntegrityError as exc:
        raise NameTaken from exc
