"""Offline two-view demonstration. No sockets, client assets or live database."""
from pathlib import Path
import sys
from tempfile import TemporaryDirectory

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'src'))

from hjyy.sync.avatar import AVATAR, SCHEMA_VERSION, initial_state
from hjyy.sync.delta import changes
from hjyy.sync.schema import View
from hjyy.sync.snapshot import creation_props
from hjyy.sync.store import Checkpoints

PID = b'local-demo-1'


def alter(draft):
    draft['equip_views']['hide_weapon'] = True
    draft['jump']['JP'] = 80
    draft['normal_stuffs_data'][7] = {'No': 123, 'wrap_count': 2, 'ts_got': 300}
    draft['normal_stuffs_data'][7]['wrap_count'] -= 1
    draft['aoi_data']['tag'] = 'test-zone'
    return b'OK'


def fields(delta):
    return '、'.join('.'.join(map(str, change.path)) for change in delta)


def run(path):
    with Checkpoints(path) as db:
        props = db.load(PID, 21, AVATAR, SCHEMA_VERSION, initial_state())
        before = props.snapshot(View.STORE)
        owner = props.join('owner', 1, 21)
        friend = props.join('friend', 1, 22)
        baseline = {}
        for who in (owner, friend):
            first = props.prepare(who)
            creation_props(props, first).SerializeToString()
            baseline[who] = first
            props.sent(first)
        receipt = db.execute(PID, props, 'example-1', alter)
        print('甲隐藏武器，把轻功值改为 80，获得两件物品后使用一件，同时更新内部区域标签。')
        for who, label in [(owner, '甲本人'), (friend, '旁观者乙')]:
            batch = props.prepare(who)
            old = baseline[who]
            rebuilt = batch.replay(who, SCHEMA_VERSION, old.revision, old.snapshot)
            if rebuilt != props.snapshot(who.view):
                raise RuntimeError('Replay does not match full projection')
            if who == friend and [c.path for c in batch.delta] != [('equip_views', 'hide_weapon')]:
                raise RuntimeError('Unexpected observer data')
            print(f'{label}收到 {fields(batch.delta)}')
            props.sent(batch)
        saved = props.snapshot(View.STORE)
        print(f'存档更新了 {fields(changes(before, saved))}')
    with Checkpoints(path) as db:
        restored = db.load(PID, 77, AVATAR, SCHEMA_VERSION, initial_state())
        retry = db.execute(PID, restored, 'example-1', alter)
        if (retry != receipt or restored.revision != 1 or restored.snapshot(View.STORE) != saved
                or db.pending(PID) != [receipt]):
            raise RuntimeError('Duplicate operation or restore mismatch')
        db.delivered(retry)
        print('重新打开临时存档并重试同一请求后，物品仍为 1 件，状态版本仍为 1。')


if __name__ == '__main__':
    with TemporaryDirectory() as tmp:
        run(Path(tmp) / 'sync-demo.sqlite3')
