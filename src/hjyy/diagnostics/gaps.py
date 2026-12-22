"""Developer-facing gap counts. No RPC values, stack text, credentials or raw payloads."""
from collections import Counter
import json
import re

from hjyy.protocol.rpc_index import build_index, lookup
from hjyy.protocol.methods import GAME_SERVICE, GATE_SERVICE
from hjyy.services.tables import BUILD, TableError, unique
from hjyy.sync.live import FieldError

SERVICE_NAMES = {
    'gate': {i: name for name, i in GATE_SERVICE.items()},
    'game': {i: name for name, i in GAME_SERVICE.items()},
}


def load_rpc_names(path):
    raw = json.loads(path.read_text(encoding='utf8'), object_pairs_hook=unique)
    if not isinstance(raw, dict) or raw.get('build') != BUILD or not isinstance(raw.get('names'), list):
        raise ValueError('Invalid RPC diagnostic catalog')
    names = raw['names']
    if not all(isinstance(n, str) and re.fullmatch(r'[A-Za-z_][A-Za-z0-9_]{0,99}', n)
               for n in names):
        raise ValueError('Invalid RPC name')
    index = build_index(names)
    if any(lookup(i) not in (None, name) for i, name in index.items()):
        raise ValueError('Diagnostic catalog collides with registered name')
    return index


def label(value):
    # Dynamic binary keys and unrecognized data are never printed.
    if type(value) is int:
        return '#'
    if isinstance(value, str) and re.fullmatch(r'[a-zA-Z_][a-zA-Z0-9_]{0,63}', value):
        return value
    return '?'


class Gaps:
    def __init__(self, journal, names=None):
        self.journal = journal
        self.names = names or {}
        self.counts = Counter()

    def record(self, category, subject, reason, *, session=None):
        key = (category, subject, reason)
        if len(self.counts) >= 4096 and key not in self.counts:
            key = (category, 'other', 'overflow')
        self.counts[key] += 1
        count = self.counts[key]
        if count & (count-1) == 0:
            self.journal.write('gaps', category=key[0], subject=key[1], reason=key[2],
                               count=count, session_id=session.session_id if session else None)

    def error(self, error, session=None):
        if isinstance(error, TableError):
            key = f'{label(error.table)}.{error.key or "-"}.{label(error.field)}'
            self.record('table', key, error.reason, session=session)
        elif isinstance(error, FieldError):
            self.record('property', '.'.join(map(label, error.path)) or 'root', error.reason,
                        session=session)
        else:
            self.record('runtime', 'operation', type(error).__name__, session=session)

    def rpc(self, session, channel, index, name):
        if name is None:
            channel_names = self.names if channel == 'entity' else SERVICE_NAMES.get(channel, {})
            name = channel_names.get(index)
        prefix = f'{session.entity.kind}.{channel}.{index}'
        self.record('rpc', prefix, name or 'unresolved', session=session)
        return name

    def summary(self, limit=30):
        return [dict(category=k[0], subject=k[1], reason=k[2], count=n)
                for k, n in self.counts.most_common(limit)]
