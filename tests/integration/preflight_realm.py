"""Real IPv4 loopback login and wire snapshots. All writes stay in a temporary realm."""
from contextlib import asynccontextmanager, closing
from dataclasses import replace
import os
from pathlib import Path
import shutil
import sqlite3
from tempfile import TemporaryDirectory

from hjyy.app import Server
from hjyy.config import Config, ROOT
from hjyy.sync.snapshot import creation_props
from tests.simulator.client import SimulatedClient
from tests.simulator.protocol import read_area_fields

# Allow an isolated previous-build fixture without probing the original realm.
SAMPLE = Path(os.environ.get('HJYY_R6_TEST_SAMPLE',
                             ROOT / 'runtime' / 'HJYY-Dev/catalog-fresh-sample/data/hjyy.sqlite3'))


def sample_account(source, config):
    # Never open SQLite on the original (even a read can create WAL sidecars).
    if not source.is_file() or any(Path(str(source)+s).exists() for s in ('-wal', '-journal')):
        raise ValueError('Expected a stopped, checkpointed realm')
    target = config.database
    target.parent.mkdir(parents=True)
    with source.open('rb') as src, target.open('xb') as dst:
        shutil.copyfileobj(src, dst)
    with closing(sqlite3.connect(target.as_uri()+'?mode=ro&immutable=1', uri=True)) as db:
        if db.execute('PRAGMA integrity_check').fetchall() != [('ok',)]:
            raise ValueError('Bad copy')
        row = db.execute('SELECT local_uid FROM accounts JOIN avatars a ON accounts.id=a.account_id '
                         'JOIN sync_state s ON s.entity=a.id WHERE a.remove_ts=0 '
                         'ORDER BY a.level DESC, s.revision DESC LIMIT 1').fetchone()
        if not row:
            raise ValueError('Expected a persisted character')
        return row[0]


@asynccontextmanager
async def realm(source=None):
    with TemporaryDirectory() as tmp:
        cfg = replace(Config.for_test(Path(tmp).resolve()), framework=True, catalog_items=True,
                      share_avatars=True, auto_chapter=True, spaceno=74, level_cap=129)
        if source:
            cfg = replace(cfg, users=(sample_account(source, cfg),), id_format='base64', spaceno=7, travel_checks=True)
        async with Server(cfg) as server:
            async with SimulatedClient(server.port, server.public_key, cfg.id_format) as raw:
                roles = await raw.login(cfg.users[0])
                pid = roles[0]['id'] if source else await raw.create()
                await raw.enter(pid)
                player = server.world.players[raw.entity.guid]
                yield server, raw, player


def project(player, observer):
    state = player.actor.properties
    target = state.guid + 1 if observer else state.guid
    recipient = state.join('preflight', player.view.epoch, target)
    try:
        message = creation_props(state, state.prepare(recipient))
        return read_area_fields(message.props)
    finally:
        state.leave(recipient)


async def snapshots(source=None):
    async with realm(source) as (_, raw, player):
        return raw.properties, project(player, True)
