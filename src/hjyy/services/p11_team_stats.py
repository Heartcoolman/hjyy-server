"""TW 63.1.1.79 server-only draft, authoritative combat deltas only.

damage_stat_service:219..284 reads self totals from team_nostub_data; :691,851
accumulates *deltas* in the peer cache. avatar/damage_stat:119,168,215,251,302,
325,361,393 defines c_* vs h_*, heal/skill and instigator IDs. :300,551,555
controls leader reset, receiving team updates, and hiding one's contributions.
"""
from collections import defaultdict
from copy import deepcopy
from dataclasses import dataclass, field

from hjyy.sync.p11_team import METRICS, TEAM_STAT_FIELDS
from hjyy.sync.schema import View

CALLS = {'damage_stat_clear_team': 0, 'damage_stat_set_sync_flag': 1, 'damage_stat_hide_self': 1}
SERVER_DRAFT_POLICY = {
    'sharing': 'Roster changes reset the local team view. Never replay missing private contributions.',
    'schedule': 'Coalesce authoritative hit events until the next locked owner tick.',
}
_SOURCE, _BEAR = 'initiate_skill_data', 'bear_data'


def skill_number(value):
    if hasattr(value, 'get'):
        value = value.get('id', value.get('No', 0))
    return value if type(value) is int and value >= 0 else 0


def _pid(player):
    return player.actor.entity.wire_id


def _props(player):
    return player.actor.properties.snapshot_root('damage_stat_data', View.OWNER)


def _update(row, value, critical, prefix):
    for k, amount in (('val', value), ('times', 1), ('cri', int(critical))):
        row[prefix + k] = row.get(prefix + k, 0) + amount
    row[prefix + 'max'] = max(row.get(prefix + 'max', 0), value)


def _detail(row, record, prefix):
    metric, amount, skill, target, number, nickname, is_player, critical = record
    kind = int(metric.endswith('heal'))
    if metric.startswith('taken_'):
        key = str(kind).encode() + b'_' + target
        group = row.setdefault(_BEAR, {}).setdefault(key, dict(
            type=kind, fromer_type=is_player, No=number, nickname=nickname, detail_data={}))
        child = group['detail_data'].setdefault(f's_{skill}', dict(No=skill, type=0))
    else:
        group = row.setdefault(_SOURCE, {}).setdefault(f'{kind}_{skill}', dict(
            type=kind, is_buff=0, skill_id=skill, targets={}))
        child = group['targets'].setdefault(target, dict(No=number, nickname=nickname))
    for item in (group, child):
        _update(item, amount, critical, prefix)


@dataclass
class Sheet:
    tid: bytes
    first: int = 0
    totals: dict = field(default_factory=lambda: dict.fromkeys(METRICS, 0))
    details: dict = field(default_factory=lambda: {_SOURCE: {}, _BEAR: {}})


class Statistics:
    def __init__(self, manager):
        self.manager, self.book = manager, manager.book
        self.sheets, self.cleared, self.stamps = {}, {}, {}
        self.pending = defaultdict(list)
        self.revisions = defaultdict(int)
        self.shared = {}

    def _team(self, pid):
        team = self.book.by_member.get(pid)
        return team.tid if team else b''

    def offline(self, pid):
        for store in (self.sheets, self.pending, self.cleared, self.stamps, self.revisions, self.shared):
            store.pop(pid, None)
        for queue in self.pending.values():
            queue[:] = [entry for entry in queue if entry[1] != pid]

    def clear(self, pid, *, notified=False):
        self.sheets.pop(pid, None)
        self.pending.pop(pid, None)
        for queue in self.pending.values():
            queue[:] = [entry for entry in queue if entry[1] != pid]
        self.cleared[pid] = int(self.manager.clock()), notified
        self.revisions[pid] += 1

    def _sheet(self, pid):
        tid = self._team(pid)
        if pid not in self.sheets or self.sheets[pid].tid != tid:
            self.sheets[pid] = Sheet(tid)
            self.revisions[pid] += 1
        return self.sheets[pid]

    def record(self, player, actor, amount, skill, metric, critical=False, blocked=False):
        pid = _pid(player)
        if (self.book.active(pid) is not player or type(amount) is not int or amount <= 0
                or metric not in METRICS):
            return
        sheet = self._sheet(pid)
        is_player = int(actor.entity.kind == 'Avatar')
        number = 0 if is_player else actor.template
        if is_player:
            nickname = actor.properties.snapshot_root('base', View.OWNER)['nickname']
        else:
            nickname = self.manager.world.tw.rows['monsters_show'].get(number, {}).get('name', '')
        record = (metric, amount, skill_number(skill), actor.entity.wire_id, number,
                  nickname, is_player, bool(critical))
        sheet.first = sheet.first or int(self.manager.clock())
        sheet.totals[metric] += amount
        _detail(sheet.details, record, 'h_')
        self.revisions[pid] += 1
        if not sheet.tid or _props(player).get('hide_self'):
            return
        for peer in self.book.by_member[pid].profiles:
            other = self.book.active(peer)
            if (peer != pid and other and not _props(other).get('forbid_sync')
                    and not self.book.blocked(pid, peer)):
                self.pending[peer].append((sheet.tid, pid, record))

    def _event(self, pid, kind, data):
        self.manager.send(pid, 'damage_stat_do_event', dict(event='EVENT_SYNC_PLAYER_' + kind, data=data))

    def _flush_deltas(self, pid, state):
        groups = {}
        for team_id, sender, record in self.pending.pop(pid, ()):
            if (state.get('forbid_sync') or team_id != self._team(pid) or team_id != self._team(sender)
                    or not (peer := self.book.active(sender)) or _props(peer).get('hide_self')
                    or self.book.blocked(pid, sender)):
                continue
            simple, detail = groups.setdefault(sender, ({'pid': sender}, {_SOURCE: {}, _BEAR: {}}))
            metric, amount = record[:2]
            for name in (metric, f'stat_{metric}_ac'):
                simple.setdefault(name, {'value': 0})['value'] += amount
            for name in ('stat_ts', 'stat_ts_ac'):
                simple[name] = {'value': self.sheets[sender].first}
            _detail(detail, record, 'c_')
        for sender, (simple, detail) in groups.items():
            self._event(pid, 'SIMPLE_DATA', simple)
            self._event(pid, 'SOURCE_DATA', {sender: detail})

    def _snapshot(self, pid, sheet, settings):
        rows = {k: {} for k in TEAM_STAT_FIELDS}
        for metric, value in sheet.totals.items():
            for name in (metric, f'stat_cumu_{metric}', f'stat_{metric}_ac'):
                rows[name][pid] = value
        for k in ('stat_ts', 'stat_ts_ac'):
            rows[k][pid] = sheet.first
        for k in ('stat_cumu_time', 'stat_cumu_time_ac'):
            rows[k][pid] = 0
        rows['stat_hide_self'][pid] = settings.get('hide_self', 0)
        if team := self.book.by_member.get(pid):
            for peer in team.profiles:
                if peer != pid and (other := self.book.active(peer)):
                    rows['stat_hide_self'][peer] = _props(other).get('hide_self', 0)
        return rows

    async def tick_locked(self, player):
        pid = _pid(player)
        team = self.book.by_member.get(pid)
        if pid not in self.sheets and pid not in self.cleared and not self.pending.get(pid):
            # Joining an idle team is not a damage event. Leave default empty
            # counters alone unless the roster has a visibility override.
            if not team or not any(self.shared.get(k) for k in team.profiles):
                return
        sheet = self._sheet(pid)
        settings = _props(player)
        self._flush_deltas(pid, settings)
        visibility = tuple((k, self.shared.get(k, 0)) for k in team.profiles) if team else ()
        version = self.revisions[pid], visibility
        if self.stamps.get(pid) == version:
            return
        counters = self._snapshot(pid, sheet, settings)
        details = deepcopy(sheet.details)
        xps = dict(ts_start=sheet.first, ts_start_ac=sheet.first, sum_last_time=0, sum_last_time_ac=0,
                   **{'sum_' + metric: amount for metric, amount in sheet.totals.items()})
        cleared = self.cleared.get(pid)

        def update(state):
            state['team_nostub_data'].update(counters)
            stats = state['damage_stat_data']
            stats.update(details, xps=xps)
            if cleared is not None:
                stats['clear_self_stat_ts'] = cleared[0]

        from .combat import live_edit
        if live_edit(self.manager.world, player, ('team_nostub_data', 'damage_stat_data'), update):
            await self.manager.world.flush_owner(player)
        else:
            await self.manager.commit(player, update)
        self.stamps[pid] = version
        if cleared is not None and self.cleared.get(pid) is cleared:
            self.cleared.pop(pid, None)
            if not cleared[1]:
                self._event(pid, 'CLEAN_STAT', {})
                self._event(pid, 'ENTER_BOSS_COMBAT_CLEAR', {})

    async def request(self, player, name, args):
        pid = _pid(player)
        if name == 'damage_stat_clear_team':
            team = self.book.by_member.get(pid)
            if not team or team.leader != pid:
                player.session.log('protocol', event='damage_stat_clear_denied')
                return
            for peer in team.profiles:
                if self.book.active(peer):
                    self.clear(peer)
        else:
            value, = args
            if type(value) not in (int, bool) or value not in (0, 1):
                player.session.log('protocol', event='damage_stat_flag_denied')
                return
            key = 'hide_self' if name == 'damage_stat_hide_self' else 'forbid_sync'
            flag = int(value if key == 'hide_self' else not value)
            if _props(player).get(key) != flag:
                await self.manager.commit(player, lambda data: data['damage_stat_data'].update({key: flag}))
                if key == 'hide_self':
                    self.shared[pid] = flag
                    if flag:
                        for queue in self.pending.values():
                            queue[:] = [entry for entry in queue if entry[1] != pid]
                elif flag:
                    self.pending.pop(pid, None)
                self.revisions[pid] += 1
        await self.tick_locked(player)
