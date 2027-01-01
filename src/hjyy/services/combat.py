"""TW 63.1.1.79 skill state. The client reports animation cues, never outcomes."""
from contextlib import AsyncExitStack, asynccontextmanager, contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field, replace
import json
import math
import time
from time import perf_counter
from uuid import uuid4

from hjyy.storage import database
from hjyy.sync.engine import Properties
from hjyy.sync.equipment import WORN
from hjyy.sync.schema import Rule, View
from . import battle_effects as buffs, skill_panel
from . import kill_rewards
from .battle_math import attack_kind, battle_config, elemental_inputs, elements, player_attrs
from .battle_range import can_begin, facing, in_reach, incidental_target
from .monsters import refresh
from .movement import movement_delivery
from .tables import TableError, positive
from .tw_contracts import sync_event

SCHOOL_RES_MAX = 100
TIMERS = '_combat_timers'  # Optional SERVER | KEEP bytes in base. Never a wire field.
_timing = ContextVar('combat_timing', default=None)
_after_push = ContextVar('combat_checkpoints', default=None)
_owners = ContextVar('combat_owners', default=None)


@asynccontextmanager
async def participants(owners):
    """Acquire the whole set once. A queued asyncio waiter also owns its turn."""
    ordered = {p.actor.guid: p for p in owners}
    async with AsyncExitStack() as stack:
        with measure_phase('lock_ms'):
            for guid in sorted(ordered):
                await stack.enter_async_context(ordered[guid].lock)
        # finish_locked joins a shielded child task before releasing these
        # locks. Clear the shared mapping on exit to expire inherited access.
        token = _owners.set(ordered)
        try:
            yield ordered
        finally:
            ordered.clear()
            _owners.reset(token)


def owns(player):
    held = _owners.get()
    return held is not None and held.get(player.actor.guid) is player


def observing():
    return _timing.get() is not None


@contextmanager
def observe(session, name, started):
    """One record per locked RPC. Never add timing data to client packets."""
    locked = perf_counter()
    times = dict(commit_ms=0., push_ms=0., lock_ms=0.)
    token = _timing.set(times)
    pending = []
    pushes = _after_push.set(pending)
    try:
        with database.measure_wait() as waits:
            yield
    finally:
        _after_push.reset(pushes)
        for checkpoint in pending:
            checkpoint.ready.set()
        _timing.reset(token)
        elapsed = (perf_counter() - locked) * 1000
        # Existing explicit phases include transaction overhead. Count any
        # otherwise uninstrumented SQLite waits without counting them twice.
        db_ms = waits[0] * 1000
        times['commit_ms'] = max(times['commit_ms'], db_ms)
        times['compute_ms'] = max(0., elapsed - sum(times.values()))
        times['lock_ms'] += (locked - started) * 1000
        session.log('protocol', event='combat_timing', rpc_name=name, db_ms=round(db_ms, 3),
                    **{k: round(v, 3) for k, v in times.items()})


@contextmanager
def measure_phase(key):
    times = _timing.get()
    if times is None:
        yield
        return
    start = perf_counter()
    try:
        yield
    finally:
        times[key] += (perf_counter() - start) * 1000


def live_edit(world, player, roots, mutate):
    """Only a live character owner can publish without a database receipt."""
    props = player.actor.properties
    if not isinstance(props, Properties) or props.entity_id is None:
        return False
    if not player.lock.locked():
        raise RuntimeError('Character lock required')
    if world.players.get(player.actor.guid) is not player or player.session.state != 'IN_GAME':
        raise ValueError('Expired character session')
    props.edit_live(roots, mutate)
    return True


def _stores_timers(player):
    schema = getattr(player.actor.properties, 'schema', None)
    return isinstance(schema, Rule) and 'base' in schema.children and TIMERS in schema.children['base'].children


def _put_timers(base, encoded):
    if encoded:
        base[TIMERS] = encoded
    else:
        base.pop(TIMERS, None)


def _timer_number(value):
    # Absolute times and pools must also be representable when projected
    # in tenths on the signed integer wire. Reject bool and non-finite JSON.
    return type(value) in (float, int) and 0 <= value < 2**63 // 10


def _timer_entries(saved, group):
    entries = saved.get(group)
    if type(entries) is not dict:
        return
    for key, entry in entries.items():
        if (type(entry) is dict and _timer_number(entry.get('expires_at'))
                and key.isascii() and key.isdecimal() and len(key) <= 10):
            yield int(key), entry, entry['expires_at']


def _row(tw, school, no):
    # common_prop/skills.py:26,400 creates default SkillItem(_level=1).
    sid = f'{no}_1'
    row = tw.rows.get('skill', {}).get(sid)
    base = tw.rows.get('avatar_skill_base', {}).get(no)
    if row is None or base is None:
        raise TableError('skill', sid, reason='unsupported_default')
    cd = row.get('cd')
    if cd is None:
        cd = base.get('cd')
    if cd is None:
        cd = 0.0
    if (row.get('sid') != sid or row.get('id') != no or row.get('school') != school
            or base.get('id') != no or base.get('school') != school
            or row.get('level', 1) != 1
            or type(cd) not in (int, float) or isinstance(cd, bool) or cd < 0):
        raise TableError('skill', sid, reason='unsupported_default')
    cd = float(cd)
    if row.get('cd') != cd:
        row = dict(row, cd=cd)
    return row


def _amount(value):
    return value if (type(value) in (int, float) and not isinstance(value, bool)
                     and value > 0) else 0


def _skill_ids(raw, tw):
    if raw is None:
        return []
    values = raw if type(raw) in (tuple, list) else (raw,)
    rows = tw.rows.get('skill') if tw is not None else None
    result = []
    for value in values:
        if not positive(value):
            continue
        if rows is not None and f'{value}_1' not in rows:
            continue
        result.append(value)
    return result


def _same_cd_ids(row):
    raw = row.get('same_cd_skill')
    values = raw if type(raw) in (tuple, list) else (raw,)
    return tuple(value for value in values if positive(value))


def mana_cost(growth, skill, attrs, effects):
    # avatar/skill_item.py:63 COST_MP applies the owner's reductions then ceil.
    # common_prop/buff_own.py initializes vam_mp_reduce to a factor of 1.
    cost = (growth.get('MP') or 0) * (1 - skill.get('mp_reduce_rate', 0))
    cost *= 1 + attrs.get('RATE_UP_MP', 0)
    cost *= 1 + buffs.modifier(effects, 'vam_mp_reduce')
    return max(0, math.ceil(cost))


def monster_manager(world, player):
    for manager in (getattr(world, 'piaomiaolu', None), getattr(world, 'p11_pve', None),
                    getattr(getattr(world, 'p11_team', None), 'dummy', None)):
        if manager is not None and manager.supported(player.actor.body.spaceno):
            return manager
    return getattr(world, 'dungeons', None)


def visible(world, player, eid, *, selection=False):
    """Both the current world and this exact AOI subscription must agree."""
    if type(eid) is not bytes or not eid:
        return
    if eid == player.actor.entity.wire_id:
        return player.actor
    scene = player.actor.body.spaceno
    dungeons = monster_manager(world, player)
    inst = dungeons.instance_for_player(player) if dungeons is not None else None
    if inst is not None:
        # Strictly scoped to this team's private monster pool and instance members.
        current = dungeons.candidates_for(player) or {}
    else:
        current = (world.candidates(scene, simulator=player.session.is_simulator, viewer=player)
                   if hasattr(world, 'piaomiaolu') else
                   world.candidates(scene, simulator=player.session.is_simulator))
        # A cue can arrive between the task's lifetime limit and the next tick.
        now = time.time()
        current.update({mob.guid: mob for mob in player.view.private_monsters.values()
                        if mob.body.point.scene == scene and mob.body.expires is not None
                        and now < mob.body.expires})
    for guid, member in player.view.members.items():
        actor = member.actor
        if actor.entity.wire_id == eid and current.get(guid) is actor:
            if selection and actor.entity.kind in ('Npc', 'BattleNpc'):
                # TouchPickManager._filter_entity:422–437 checks template
                # flags. A cinematic actor may still be visible to everyone.
                if getattr(actor, 'instance_wide', False) and world.tw.get('npcs', actor.template).get('forbid_to_click'):
                    return
                return actor
            if actor.entity.kind == 'BattleNpc':
                from . import assassination
                if assassination.is_target(world, player, actor):
                    return actor
            if actor.entity.kind == 'Monster' and actor.body.died is None:
                if getattr(actor, 'instance_wide', False) and actor.body.point.template.get('is_able_choosed') == 0:
                    return
                return actor
            if actor.entity.kind == 'Avatar' and not world.players[guid].combat.dead:
                return actor


def visible_dead_ally(world, player, eid):
    """A downed same-scene avatar in the player's current AOI subscription."""
    if type(eid) is not bytes or not eid or eid == player.actor.entity.wire_id:
        return
    scene = player.actor.body.spaceno
    dungeons = monster_manager(world, player)
    inst = dungeons.instance_for_player(player) if dungeons is not None else None
    if inst is not None:
        current = dungeons.candidates_for(player) or {}
    else:
        candidates = getattr(world, 'candidates', None)
        if candidates is not None:
            current = candidates(scene, simulator=player.session.is_simulator)
        else:
            current = {guid: owner.actor for guid, owner in world.players.items()}
    for guid, member in player.view.members.items():
        actor = member.actor
        if (actor.entity.wire_id == eid and actor.entity.kind == 'Avatar'
                and actor.body.spaceno == scene and current.get(guid) is actor):
            owner = world.players.get(guid)
            if owner is not None and owner.combat.dead:
                return actor


def _public_target(player, eid):
    if eid and any(mob.entity.wire_id == eid for mob in player.view.private_monsters.values()):
        return b''
    return eid


def _teammates(world, player, actor):
    teams = getattr(world, 'teams', None)
    if teams is None:
        return False
    own = teams.by_member.get(player.actor.entity.wire_id)
    return own is not None and teams.by_member.get(actor.entity.wire_id) is own


def friendly_party(world, player, actor, row):
    party = row.get('target_party') or ()
    if actor is player.actor:
        return 4 in party or 1 in party or row.get('type') in (4, 6, 7)
    if 1 in party:
        return True
    if 3 in party:
        return _teammates(world, player, actor)
    # Group heals can carry a selected ally even when their damage cue
    # only lists hostile targets. Never relax an explicit team restriction.
    return row.get('type') == 6


def valid_party(player, actor, row):
    if actor is None:
        return False
    world = getattr(getattr(getattr(player, 'session', None), 'app', None), 'world', None)
    if world is not None:
        from . import assassination
        if assassination.permitted(world, player, actor, row):
            return True
    from . import p11_battlefield, p11_spar
    decision = p11_battlefield.valid_party(player, actor, row)
    if decision is not None:
        return decision
    party = row.get('target_party') or (0,)
    if actor.entity.kind == 'Monster':
        return 0 in party
    if actor.entity.kind == 'Avatar':
        if row.get('target_type') == 3:
            target = world.players.get(actor.guid) if world else None
            return (actor is not player.actor and target is not None and target.actor is actor
                    and target.combat.dead and friendly_party(world, player, actor, row))
        if actor is player.actor:
            return friendly_party(world, player, actor, row)
        from . import lunjian_battle
        if world is not None and lunjian_battle.battle_for(world, player) is not None:
            target = world.players.get(actor.guid)
            return (target is not None and target.actor is actor and 0 in party
                    and row.get('type') != 6 and lunjian_battle.can_damage(world, player, target))
        if p11_spar.battle_for(world, player) is not None:
            target = world.players.get(actor.guid)
            return (target is not None and target.actor is actor and 0 in party
                    and row.get('type') != 6 and p11_spar.can_damage(world, player, target))
        if world is not None and 0 in party and row.get('type') != 6:
            from . import p11_treasure_guild_war as wars
            target = world.players.get(actor.guid)
            if target and target.actor is actor and wars.war_pair(world, player, target):
                return True
        # combat_consts.TARGET_TEAM_FRIEND is narrower than TARGET_FRIEND.
        return friendly_party(world, player, actor, row)
    return False


def _cast_error(tw, player, actor, row, *, starting=True):
    if actor is None:
        return 'cast_target_not_visible'
    if not (starting and incidental_target(row)) and not valid_party(player, actor, row):
        return 'cast_target_party'
    check = can_begin if starting else in_reach
    if not check(tw, player.actor, actor, row):
        return 'cast_out_of_reach'


def _visible_target(world, player, target_id, row):
    if type(target_id) is not bytes:
        return False
    if not target_id:
        return row.get('target_type') in (None, 0, 3, 4)
    if (row.get('target_type') or 0) == 3:
        actor = visible_dead_ally(world, player, target_id)
        return actor is not None and valid_party(player, actor, row)
    return _cast_error(world.tw, player, visible(world, player, target_id), row, starting=False) is None


def _target_variant(first, row):
    # client/consts/skill_consts:186 and skill_use_helper:64–74,562–569.
    # The client chooses the alternative *before* reporting the first cast.
    return (first.get('skill_change_on_start') == (3, row['id'])
            and row.get('main_skill') == first['id'] and row.get('use_same_cd') == 1)


def _distance_variant(first, row):
    # skill_use_helper:515–535, skill_consts.SKILL_REPLACE_BEYOND_DISTANCE=1.
    # The client compares the *3D* distance before submitting the combo ID.
    if row.get('main_skill') == first['id'] and row.get('use_same_cd') == 1:
        for spec, params in zip(first.get('skill_change_on_start2', ()),
                                first.get('change_start2_param', ())):
            if spec == (1, row['id']) and params and _amount(params[0]):
                return params[0]


def _combo_mode(tw, player, row, locked):
    # 6202.combo_mode = (6203,6205). The derived rows declare enemy and
    # ally respectively. Do not let a client switch branches or retarget.
    for no in row.get('combo_mode', ()):
        choice = tw.get('skill', f'{no}_1')
        if (choice.get('main_skill') == row.get('main_skill')
                and _matches_living_target(player, locked, choice)):
            return no


def _charge_ratio(player, row, now, buffer):
    # skill_state_xuli:24,75–86,102–105 -> b1_skills_wuxue.xuli. The
    # timestamp in AvatarSkillBeginInfo is not trusted. SERVER_DRAFT_POLICY:
    # the displayed xuli_point separates the two xuli_damage_per tiers.
    token, until = getattr(player, 'b1_skill_runtime', {}).get('hold', (None, 0))
    if token != (player.view.epoch, row['id']) or now > until + buffer:
        return
    elapsed = min(row['max_xuli_time'], now - (until - row['max_xuli_time']))
    if elapsed >= row['min_xuli_time']:
        return row['xuli_damage_per'][int(elapsed >= row['xuli_point'])]


def _matches_living_target(player, actor, row):
    # target.py:79–85,1025–1026,1140–1148. Friendly targeting does not
    # include the caster unless TARGET_SELF is explicitly present.
    if not actor or row.get('target_type') == 3:
        return False
    if row.get('target_type') == 4 and actor.entity.kind != 'Avatar':
        return False
    if actor is player.actor:
        return 4 in (row.get('target_party') or ())
    return valid_party(player, actor, row)


@dataclass(slots=True)
class Cast:
    row: object
    growth: object
    main: int
    tid: int
    epoch: int
    target: bytes
    expiry: float
    points: set = field(default_factory=set)
    yaw: float = 0.0
    zongpai_no: int = -1
    field_cues: tuple = ()
    next_field: int = 0
    combo_target: bytes = b''


async def finish(world, player, receipt=None):
    deferred = isinstance(receipt, kill_rewards.Checkpoint)
    try:
        with measure_phase('push_ms'):
            async with movement_delivery(player.session):
                await world.flush_owner(player)
        if deferred:
            receipt.pushed = True
            return
    finally:
        # RPCs release after the task callbacks too. A field tick has no
        # enclosing RPC, so release here even if the socket was lost.
        if deferred and _after_push.get() is None:
            receipt.ready.set()
    if receipt:
        with measure_phase('commit_ms'):
            await world.app.db.delivered(receipt)


async def dismount(world, player, *, received_at=None):
    if player.actor.properties.has_root('mount'):
        from .mounts import dismount_realtime_locked
        await dismount_realtime_locked(world, player, time.monotonic() if received_at is None else received_at)


def _shield_attrs(player, effects, shields):
    from .lunjian_battle import duel_for
    actor = player.actor
    try:
        attrs = player_attrs(actor)
    except (AttributeError, KeyError, TypeError):
        attrs = dict(actor.properties.snapshot_root('attr', View.OWNER))
    # The saved character can still be at full HP while the duelist is wounded.
    app = getattr(getattr(player, 'session', None), 'app', None)
    world = getattr(app, 'world', None)
    duel = duel_for(world, player) if world else None
    if duel:
        attrs['HP'], attrs['HP_MAX'] = duel.vitals(player)
    # Unmodified detail stats are not in attr. Query them only for newly
    # activated named-stat shields, using the panel's own unlock checks.
    names = {key for no, fx in effects.items() if no not in shields
             and (key := fx.row.get('atk_per_shield_name')) and key not in attrs}
    if names and world:
        from . import attribute_panel
        attrs.update(attribute_panel._values(actor.properties, world.tw, names, config=app.config))
    return attrs


def avatar_death(hit=None):
    # state_die.enter and player_other/sync_die.die both deserialize
    # FushenDeadInfo before continuing. InfoBase indexes all three slots
    # even when baby_id is empty (no possession).
    # HitServer.parse_and_get_anim takes len(hit) even on a reconnect.
    return [[] if hit is None else hit, False, [b'', b'', b'']]


@dataclass
class RecordedLife:
    effect: buffs.Effect
    hp: int
    due: float
    triggered: bool = False
    owner: object = None  # exact duel overlay, never a persistent identity


@dataclass
class Combat:
    last_tid: int = 0
    pending_cd: int | None = None
    reported_cd: tuple | None = None
    last_ended: tuple | None = None
    duration: float = 0
    deadlines: dict = field(default_factory=dict)
    common_id: int | None = None
    common_end: float = 0
    combo: int | None = None
    failed_combo: int | None = None
    combo_target: bytes = b''
    combo_until: float = 0
    # SkillBase.init_skill:84 keeps this id through change_next_combo:134–150.
    # For a replaced attack it differs from both the learned slot and last hit.
    started_skill: int | None = None
    fields: list = field(default_factory=list)
    room_pushes: dict = field(default_factory=dict)
    effects: dict = field(default_factory=dict)
    # TW record_hp effects and their delayed successors are change_space_delete.
    # Never carry a queued restore into a new instance or a fresh character.
    recorded_life: dict[int, RecordedLife] = field(default_factory=dict)
    suit_cooldowns: dict = field(default_factory=dict)
    suit_pending: dict = field(default_factory=dict)
    flight_ended: tuple | None = None
    shields: dict[int, float] = field(default_factory=dict)
    gp_shields: dict[int, float] = field(default_factory=dict)
    # A spent pool stays absent until the next application of the buff.
    spent_gp: set[tuple[int, float]] = field(default_factory=set)
    buff_hit_progress: dict[tuple[int, float], int] = field(default_factory=dict)
    dead: bool = False
    in_battle: bool = False
    manual_epoch: int | None = None
    target: bytes = b''
    cast: Cast | None = None
    charges: dict = field(default_factory=dict)
    replaced_skills: dict = field(default_factory=dict)
    same_cd: dict = field(default_factory=dict)
    pending_since: float = 0
    # Matches the live base root, which may be newer than SQLite.
    _projected_timers: bytes = b''

    def checkpoint(self, tw, now, *, closing=False):
        """Only absolute Unix expirations and consumable balances. Scene cues,
        targets, manual combat, combos and monotonic movement clocks stay local.
        """
        deadlines = {no: end for no, end in self.deadlines.items() if end > now}
        charges = {}
        for no, (left, end) in self.charges.items():
            if end > now and left > 0:
                charges[no] = dict(remaining=left, expires_at=end)
            elif left > 0:
                # Time offline counts toward the subsequent main cooldown.
                after = end + tw.get('skill', f'{no}_1')['cd']
                if after > now:
                    deadlines[no] = max(deadlines.get(no, 0), after)
        if self.pending_cd and self.pending_cd not in self.charges and self.duration > 0:
            # Reserve on the debit itself so a disconnect before SkillEnd
            # cannot refund it. An actual end replaces this provisional time.
            end = (now if closing else self.pending_since) + self.duration
            if end > now:
                deadlines[self.pending_cd] = max(deadlines.get(self.pending_cd, 0), end)
        effects = {}
        for no, fx in self.effects.items():
            end = fx.start + fx.duration
            if not fx.duration or end <= now or not buffs.transferable(fx.row):
                continue
            entry = dict(level=fx.row.get('level', 1), expires_at=end, stacks=fx.stacks)
            if no in self.shields:
                entry['shield'] = self.shields[no]
            if no in self.gp_shields or (no, fx.start) in self.spent_gp:
                entry['gp'] = self.gp_shields.get(no, 0)
            times = fx.row.get('hit_start_times')
            if times:
                index = self.buff_hit_progress.get((no, fx.start), 0)
                entry['remaining'] = len(times) - index
                if index < len(times):
                    entry['next_hit'] = dict(expires_at=fx.start + times[index])
            effects[no] = entry
        suits = {no: dict(expires_at=end) for no, end in self.suit_cooldowns.items() if end > now}
        if not (deadlines or charges or effects or suits):
            return b''
        data = dict(cooldowns={no: dict(expires_at=end) for no, end in deadlines.items()},
                    charges=charges, effects=effects)
        if suits:
            data['suit_cooldowns'] = suits
        return json.dumps(data, separators=(',', ':'), allow_nan=False).encode()

    def restore_checkpoint(self, tw, data, scene, now):
        """Checkpoints.load post_restore, before the owner's initial projection."""
        base = data['base']
        encoded = base.get(TIMERS)
        if not encoded:
            return False
        try:
            saved = json.loads(encoded)
        except (ValueError, TypeError, RecursionError):
            saved = {}
        if type(saved) is not dict:
            saved = {}
        for no, _, end in _timer_entries(saved, 'suit_cooldowns'):
            if end > now and f'{no}_1' in tw.rows['buffs']:
                self.suit_cooldowns[no] = end
        for group in ('cooldowns', 'charges'):
            for no, entry, end in _timer_entries(saved, group):
                row = tw.rows['skill'].get(f'{no}_1')
                if not row:
                    continue
                if group == 'charges':
                    left = entry.get('remaining')
                    if not positive(left) or left >= row.get('release_count', 1):
                        continue
                    if end > now:
                        self.charges[no] = (left, end)
                        continue
                    end += row['cd']
                if end > now:
                    self.deadlines[no] = max(self.deadlines.get(no, 0), end)
        for no, entry, end in _timer_entries(saved, 'effects'):
            if not positive(entry.get('level')) or any(
                    not _timer_number(entry[k]) for k in ('shield', 'gp') if k in entry):
                continue
            row = tw.rows['buffs'].get(f"{no}_{entry['level']}")
            if (not row or row['No'] != no or not buffs.transferable(row) or end <= now
                    or base.get('dead_client_info') and row.get('die_delete', 1)):
                continue
            stacks = entry.get('stacks')
            if not positive(stacks) or stacks > len(row.get('buff_level_coefficient') or (1,)):
                continue
            start = now
            times = row.get('hit_start_times')
            if times:
                if type(entry.get('remaining')) is not int:
                    continue
                index = len(times) - entry['remaining']
                if not 0 <= index <= len(times):
                    continue
                if index < len(times):
                    next_hit = entry.get('next_hit')
                    if type(next_hit) is not dict or not _timer_number(next_hit.get('expires_at')):
                        continue
                    start = next_hit['expires_at'] - times[index]
                    if start > now or start >= end:
                        continue
                    # Never replay missed attacks or heals on login.
                    while index < len(times) and start + times[index] < now:
                        index += 1
                self.buff_hit_progress[no, start] = index
            self.effects[no] = buffs.Effect(row, start, scene, end - start, stacks)
            if 'shield' in entry:
                self.shields[no] = entry['shield']
            if 'gp' in entry:
                if entry['gp']:
                    self.gp_shields[no] = entry['gp']
                else:
                    self.spent_gp.add((no, start))
        if self.effects:
            data['buffs_data'] = buffs.fields(self.effects)
        self._projected_timers = self.checkpoint(tw, now)
        _put_timers(base, self._projected_timers)
        return self._projected_timers != encoded

    def logout_change(self, player, ended):
        if not _stores_timers(player):
            return
        encoded = self.checkpoint(player.session.app.world.tw, ended, closing=True)
        if encoded == self._projected_timers and getattr(player.actor.properties, 'dirty_since', None) is None:
            return

        def save(state):
            _put_timers(state['base'], encoded)
            return b'combat_logout'
        return save

    async def save_dirty(self, world, player, *, periodic=False):
        """Use the same owner lock and transaction as rewards and logout."""
        since = getattr(player.actor.properties, 'dirty_since', None)
        if since is None or periodic and time.monotonic() - since < world.app.config.save_interval:
            return
        receipt = await self.commit(world, player, checkpoint=True)
        if receipt:
            await world.app.db.delivered(receipt)

    @property
    def forbid_move(self):
        return self.dead or buffs.has(self.effects, 'fb_move')

    def restore_death(self, player):
        self.dead = True
        player.actor.sync(sync_event('Die'), avatar_death(), observers=False)

    @staticmethod
    def resolve_killer(tw, base):
        # Preserve the numeric key in existing checkpoints. The owner's
        # death message concatenates the display name directly with text.
        info = base.get('dead_client_info')
        if info and info.get('is_monster') and positive(info.get('killer')):
            name = tw.get('monsters_show', info['killer']).get('name')
            if name:
                info['killer_name'] = name
        elif info and info.get('is_monster') == 0 and info.get('player_name'):
            info['killer_name'] = info['player_name']

    def enter_scene(self, tw, scene):
        self.recorded_life.clear()
        self.room_pushes.clear()
        self.effects = buffs.enter_scene(self.effects, tw, scene, time.time(), dead=self.dead)

    @staticmethod
    def skills(tw, base):
        # avatar/skills.py:169,334,346 indexes slot by integer. A locked slot
        # still shows its default icon. School 10's sparse tail keeps explicit
        # zero placeholders up to its highest panel slot.
        school = base['school']
        panels = skill_panel.rows(tw, school)
        max_slot = max((slot for slot, _ in panels), default=-1)
        slots = [0] * (max_slot + 1)
        result = {'slot': slots}
        for slot, panel in panels:
            no = panel['default_skill']
            slots[slot] = no
            while no and no not in result:
                try:
                    row = _row(tw, school, no)
                except TableError:
                    break
                result[no] = dict(skill_id=no, _level=1, cd=row['cd'])
                no = row.get('combo')
        return result

    async def commit(self, world, player, *, effects=None, battle=None, target=None, manual=None,
                     edit=None, operation=None, extra_commit=None, now=None, timers=None, pools=None,
                     death=False, realtime=False, roots=(), checkpoint=False, wear=None):
        """Transient edits stay live. Kills additionally reserve an ordered checkpoint."""
        effects = self.effects if effects is None else effects
        battle = self.in_battle if battle is None else battle
        if self.flight_ended is not None:
            epoch, ended, row = self.flight_ended
            if (not (death or self.dead) and player.view.epoch == epoch
                    and ended + row['rm_param'] > (time.time() if now is None else now)):
                effects = {k: fx for k, fx in effects.items() if k not in range(11569, 11573)}
                buffs.apply(effects, world.tw, row['No'], ended, player.actor.body.spaceno,
                            level=row['level'], battle=battle)
            else:
                self.flight_ended = None
        target = self.target if target is None else target
        # combat_service.py:507 clears the local button mode on world load.
        if manual is None:
            manual = self.manual_epoch == player.view.epoch
        epoch = player.view.epoch if manual else None
        status = battle != self.in_battle or target != self.target
        staged = timers or self
        if pools is not None or effects != self.effects:
            hp, gp, spent = pools or (self.shields.copy(), self.gp_shields.copy(), self.spent_gp.copy())
            for no, fx in effects.items():
                if no in self.effects and self.effects[no].start != fx.start:
                    hp.pop(no, None)
                    gp.pop(no, None)
            if buffs.pending_shields(effects, hp, gp, spent):
                buffs.init_shields(effects, _shield_attrs(player, effects, hp), hp, gp, spent)
            # Include the suit's deadline in the same live revision as
            # its first activation, even when the buff itself cannot travel.
            suits = staged.suit_cooldowns.copy()
            for no, fx in effects.items():
                if fx.suit_until and fx != self.effects.get(no):
                    suits[no] = fx.suit_until
            staged = replace(staged, effects=effects, shields=hp, gp_shields=gp, spent_gp=spent,
                             suit_cooldowns=suits)
        encoded = b''
        if _stores_timers(player):
            encoded = staged.checkpoint(world.tw, time.time() if now is None else now, closing=death)
        if (not checkpoint and not wear and effects == self.effects and not status
                and self.manual_epoch == epoch and not edit
                and self._projected_timers == encoded and pools is None):
            self._sync_effects(player)
            return

        public_target = _public_target(player, target)
        speed = None
        if (death or effects != self.effects) and player.actor.properties.has_root('move_data'):
            from . import mounts
            rates = mounts.speed_rates(effects)
            old_rates = mounts.speed_rates(self.effects)
            if death or rates != old_rates:
                # Fatal damage also dismounts the player inside edit() below.
                speed = mounts.live_speed(world, player, rates=rates, mount={} if death else None)
            if (rates or old_rates) and edit is None and not wear:
                # Timer-only refreshes also belong to the live projection.
                # Economic edits and checkpoint boundaries stay durable.
                realtime = True

        def change(state):
            if wear:
                for key, durability in wear.items():
                    state[WORN][key]['durability'] = durability
            if effects != self.effects:
                fields = buffs.fields(effects)
                if fields != buffs.fields(self.effects):
                    state['buffs_data'] = fields
            if status:
                state.setdefault('combat', {}).update(in_battle=battle, target_id=public_target)
            if self.manual_epoch != epoch:
                state.setdefault('combat', {})['in_manual_battle'] = manual
            if edit:
                edit(state)
            if speed is not None:
                mounts.apply_speed(state, speed)
            if encoded != self._projected_timers:
                _put_timers(state['base'], encoded)
            return b'combat'

        durable = (checkpoint or death or self.dead or operation is not None or extra_commit is not None
                   or self.in_battle and not battle)
        live_roots = set(roots)
        broken = wear and 0 in wear.values()
        if wear:
            live_roots.add(WORN)
        if broken and realtime and not durable:
            # Equip._get_equip_basic_attr:710–725. Recalculate only on
            # crossing zero, before the next skill reads the new caps.
            live_roots.update(player.actor.properties.schema.children)
        if status or self.manual_epoch != epoch:
            live_roots.add('combat')
        if effects != self.effects:
            live_roots.add('buffs_data')
        if speed is not None:
            live_roots.update(speed)
            if getattr(player, 'travel', None):
                player.travel.reconcile_rate(player, time.monotonic())
        if encoded != self._projected_timers:
            live_roots.add('base')

        def update_live(data):
            change(data)
            if broken:
                from . import growth
                growth.recalculate(data, world.tw, config=world.app.config)
            if 'attr' in data:
                attr = data['attr']
                for key in ('HP', 'MP', 'GP'):
                    minimum = 1 if key == 'HP' else 0
                    if not minimum <= attr[key] <= attr[key + '_MAX']:
                        raise ValueError('Invalid live combat resource')

        receipt = None
        # battle_hits._settle_strikes assigns an incarnation key after checking
        # capacity/ownership. Only activated players have a logout barrier.
        if (operation and operation.startswith('kill:') and not death and not self.dead
                and getattr(player, 'task', None) is not None):
            receipt = await world.change_locked(player, operation, change, extra_commit=extra_commit,
                                                defer_kill=True)
            if (pending := _after_push.get()) is not None:
                pending.append(receipt)
        elif not (realtime and not durable and live_edit(world, player, live_roots, update_live)):
            options = dict(extra_commit=extra_commit) if extra_commit else {}
            with measure_phase('commit_ms'):
                receipt = await world.change_locked(player, operation or uuid4().hex, change, **options)
        self.flight_ended = None
        for no in self.effects.keys() | effects.keys():
            previous, current = self.effects.get(no), effects.get(no)
            if ((current or previous).row.get('buff_level_coefficient')
                    and (not previous or not current or previous.stacks != current.stacks)):
                player.session.log('protocol', event='buff_stack', buff=no,
                                   stacks=current.stacks if current else 0)
        if effects != self.effects:
            self._record_life(player, effects)
        self.effects, self.in_battle, self.target = effects, battle, target
        self.suit_cooldowns = staged.suit_cooldowns
        self.shields, self.gp_shields, self.spent_gp = staged.shields, staged.gp_shields, staged.spent_gp
        self._projected_timers = encoded
        self.manual_epoch = epoch
        self._sync_effects(player)
        return receipt

    def _record_life(self, player, effects):
        """Publish the snapshot/transition only after the owner's edit succeeded."""
        if not self.recorded_life and not any(f.row.get('record_hp') for f in effects.values()):
            return
        from .battle_hits import record_life
        from .lunjian_battle import duel_for
        world = getattr(getattr(player.session, 'app', None), 'world', None)
        duel = duel_for(world, player) if world else None
        hp = (duel.vitals(player)[0] if duel else
              player.actor.properties.snapshot_root('attr', View.OWNER)['HP'])
        record_life(self.recorded_life, self.effects, effects, hp, duel)

    def protect_lethal(self, tw, effects, now, scene):
        from .battle_hits import protect_lethal
        return protect_lethal(tw, self.recorded_life, effects, now, scene)

    async def restore_life(self, world, player, now):
        """Never restore an expired match snapshot to the character or next duel."""
        if not self.recorded_life or self.dead:
            return
        from .battle_hits import life_due
        from .lunjian_battle import duel_for
        duel = duel_for(world, player)
        scene = player.actor.body.spaceno
        restored = life_due(world.tw, self.recorded_life, self.effects, now, scene, duel,
                            battle=self.in_battle)
        if not restored:
            return
        effects, saved, ready = restored
        before = (duel.vitals(player)[0] if duel else
                  player.actor.properties.snapshot_root('attr', View.OWNER)['HP'])

        def heal(data):
            attr = data['attr']
            attr['HP'] = min(attr['HP_MAX'], max(attr['HP'], saved))

        receipt = await self.commit(world, player, effects=effects, edit=None if duel else heal,
                                    now=now, roots=() if duel else ('attr',), realtime=True)
        for no in ready:
            self.recorded_life.pop(no, None)
        if duel:
            duel.heal(world, player, saved - before)
            after = duel.vitals(player)[0]
        else:
            after = player.actor.properties.snapshot_root('attr', View.OWNER)['HP']
        from .combat_effect import combat_effect
        combat_effect(player.actor, 'hp', after - before)
        await finish(world, player, receipt)

    def _sync_effects(self, player):
        alive = {(no, fx.start) for no, fx in self.effects.items()}
        self.spent_gp.intersection_update(alive)
        if buffs.pending_shields(self.effects, self.shields, self.gp_shields, self.spent_gp):
            buffs.init_shields(self.effects, _shield_attrs(player, self.effects, self.shields),
                               self.shields, self.gp_shields, self.spent_gp)
        for key in list(self.buff_hit_progress):
            if key not in alive:
                del self.buff_hit_progress[key]

    def _active_replacement(self, main, now):
        entry = self.replaced_skills.get(main)
        if entry is None:
            return None
        rid, expiry = entry
        if now <= expiry:
            return rid
        self.replaced_skills.pop(main, None)
        return None

    def _on_end_replacement(self, cast, now, tw):
        raw = cast.row.get('skill_change_on_end')
        if raw is None:
            return
        values = raw if type(raw) in (tuple, list) else (raw,)
        rid = values[0] if values else None
        rows = tw.rows.get('skill') if tw is not None else None
        if not positive(rid) or (rows is not None and f'{rid}_1' not in rows):
            return
        seconds = 0.0
        for value in values[1:]:
            if _amount(value):
                seconds = float(value)
                break
        window = max(seconds, cast.row.get('skill_change_cd') or 0,
                     cast.row.get('comb_duration') or 0)
        self.replaced_skills[cast.main] = (rid, now + window)

    def start_cd(self, value, now):
        # SkillService.report_skill_cd:482 sends skill_id=[main_id] at the
        # end of a combo or on interrupt (SkillStatePre:24, SkillBase:214).
        if type(value) is not list or len(value) != 1 or not positive(value[0]):
            return 'unmatched_cooldown'
        # SkillBase:84,227,236–237 can report the selected variant itself.
        # Charge the owner slot exactly once, even if SkillEnd arrived first.
        if self.pending_cd and value[0] == self.started_skill:
            value = [self.pending_cd]
        elif (self.cast and value[0] == self.cast.row['id']
                and self.cast.row.get('use_same_cd') == 1):
            value = [self.cast.main]
        elif (not self.pending_cd and self.last_ended
              and self.last_ended[3] == self.last_tid
              and value[0] in (self.started_skill, self.last_ended[2])
              and self.reported_cd == (self.last_ended[1], self.last_tid)):
            return
        if not self.pending_cd and self.reported_cd == (value[0], self.last_tid):
            return  # The server already closed the same cast. Never extend the deadline.
        if value[0] != self.pending_cd:
            return 'unmatched_cooldown'
        self.failed_combo, self.combo_target = None, b''
        charge = self.charges.get(value[0])
        if charge is not None and charge[0] > 0 and now <= charge[1]:
            # A multi-release skill keeps its remaining charges out of main cd.
            self.reported_cd = value[0], self.last_tid
            self.pending_cd = self.combo = None
            self.combo_until = 0
            return
        self.deadlines[value[0]] = now + self.duration
        self.reported_cd = value[0], self.last_tid
        self.pending_cd = self.combo = None
        self.combo_until = 0

    def end(self, player, data, now, *, received_at=None):
        cast = self.cast
        if (type(data) is not list or len(data) != 3
                or any(type(x) is not int or x < 0 for x in data)):
            return 'unmatched_skill_end'
        if not cast and self.last_ended:
            epoch, main, combo, tid = self.last_ended
            if (epoch == player.view.epoch and data[0] in (main, combo, self.started_skill)
                    and data[2] == tid + 1):
                return  # Expiry or server-side control already sent SkillEnd.
        if (not cast or data[0] not in (cast.main, cast.row['id'], self.started_skill)
                or data[2] != cast.tid + 1
                or cast.epoch != player.view.epoch):
            return 'unmatched_skill_end'
        # TW StateSkill.leave:197-210 clears the common timer after clear()
        # without a successor (skill_helper.py:297 sends 0). Individual
        # skill deadlines and in-state switches are independent of this exit.
        if data[1] == 0 and self.common_id == cast.main:
            self.common_end, self.common_id = 0, None
        # SkillBase.clear:236 only reports cooldown when leaving the main skill.
        if not self.combo or data[1] not in (0, cast.main, self.combo, self.failed_combo):
            self.stop(player, now, received_at=received_at)
        else:
            self.combo_until = cast.expiry
            self._finish_cast(player, now, received_at=received_at)

    def _finish_cast(self, player, now=None, *, received_at=None):
        cast = self.cast
        if cast is not None and now is not None:
            session = getattr(player, 'session', None)
            world = getattr(getattr(session, 'app', None), 'world', None)
            tw = getattr(world, 'tw', None)
            self._on_end_replacement(cast, now, tw)
            # jump_cost.is_fly_skill identifies skill exits (including
            # interruption and expiry), not ordinary jump state changes.
            if tw and cast.row.get('is_fly_skill') and cast.epoch == player.view.epoch and not self.dead:
                key = f"{player.actor.body.school}_skill_{cast.row['id']}"
                if tw.rows.get('jump_cost', {}).get(key, {}).get('is_fly_skill'):
                    from . import equipment, p11_battlefield
                    from .battle_hits import _worn
                    row = equipment.flight_passive(_worn(player.actor), tw, player.actor.body.level)
                    if row and not p11_battlefield.battle_for(world, player):
                        self.flight_ended = cast.epoch, now, row
        self.last_ended = cast.epoch, cast.main, cast.row['id'], cast.tid
        if getattr(player, 'travel', None):
            # expiry uses wall time. Movement frames use the gateway's
            # monotonic clock, so pass the decision, not the timestamp.
            player.travel.end_skill(cast, received_at, expired=now is not None and now >= cast.expiry)
        if cast.epoch == player.view.epoch:
            player.actor.sync(sync_event('SkillEnd'), {})
        self.cast = None

    def stop(self, player, now, *, received_at=None):
        if self.cast:
            self._finish_cast(player, now, received_at=received_at)
        if self.pending_cd:
            self.start_cd([self.pending_cd], now)

    def _expire_cast(self, player, now):
        if (self.cast and (self.cast.epoch != player.view.epoch or now >= self.cast.expiry)
                or self.combo_until and (now >= self.combo_until
                                        or self.last_ended[0] != player.view.epoch)):
            self.stop(player, now)

    async def begin(self, world, player, data, now, *, received_at=None):
        from . import b1_skills_wuxue, p9_guanshan, p9_zongpai, p11_battlefield as pvp, p11_dmj
        # skill_helper.py:139-283, AvatarSkillBeginInfo.__slots__. Reported
        # transforms, effect numbers and timestamps never authorize state changes.
        if type(data) is not list or len(data) != 13:
            return 'invalid_cast'
        target, waiting, no, tid = data[4], data[7], data[8], data[9]
        if (not positive(no) or not positive(tid) or tid <= self.last_tid
                or type(waiting) is not int or waiting not in (0, 1) or data[12] != []
                or type(target) is not bytes):
            return 'invalid_cast'
        ctx = pvp.cast_context(world, player, now)
        if self.dead or ctx and not ctx.enabled:
            return 'disabled_cast'
        if self.recorded_life:
            await self.restore_life(world, player, now)
            if any(r.triggered for r in self.recorded_life.values()):
                return 'disabled_cast'
        tw, actor = world.tw, player.actor
        effects = ctx.effects if ctx else self.effects
        school = actor.body.school
        special = p9_guanshan.combat_skill(tw, player, no, now)
        row = special.row if special else _row(tw, school, no)
        main = row.get('main_skill') or no
        if main == no:
            # On-end replacement rows may omit main_skill; resolve the owner
            # from the still-active skill-change window.
            for owner, (rid, expiry) in list(self.replaced_skills.items()):
                if rid != no:
                    continue
                if now <= expiry:
                    main = owner
                else:
                    self.replaced_skills.pop(owner, None)
                break
        disabled = buffs.has(effects, 'fb_skill') or buffs.has(effects, 'control')
        if disabled and row.get('decontrol') != 1:
            return 'disabled_cast'
        # A packet may arrive just before the next service tick.
        self._expire_cast(player, now)
        # combo_flash:163–170 tries the targetless failed_combo before ending
        # 5201. 5203 has no main_skill of its own and no native panel slot.
        failed = self.pending_cd is not None and no == self.failed_combo
        if failed:
            if target:
                return 'cast_target_party'
            main = self.pending_cd
        continuing = self.pending_cd == main and (no == self.combo or failed)
        combo_target = self.combo_target if continuing else b''
        if combo_target:
            if target and target != combo_target:
                return 'cast_target_party'
            target = combo_target
        # SkillBase._change_combo reads start, not main_skill, for the
        # landing half of a drop. Bind it only to a live panel combo.
        landing = row.get('mode') == 'drop' and row.get('start') != no
        if landing:
            main = row.get('start')
            if not positive(main) or self.pending_cd != main or self.combo != no:
                return 'unavailable_skill'
        first = special.first if special else _row(tw, school, main)
        props, branch = actor.properties, -1
        skills = props.snapshot_root('skills', View.OWNER)
        if not special and row.get('graph') == 'rwz_graph':
            special, skills = buffs.linked_attack(tw, actor, row, effects, skills, now)
        if not special and not ctx and props.has_root('zongpai'):
            branch = p9_zongpai.active_no(dict(skills=skills, base=props.snapshot_root('base', View.OWNER),
                                               zongpai=props.snapshot_root('zongpai', View.OWNER)), main)
            if branch > 0:
                alt = p9_zongpai.effect_row(tw, 'skill', no, branch)
                initial = p9_zongpai.effect_row(tw, 'skill', main, branch)
                if not alt or not initial or alt['id'] != no or initial['id'] != main:
                    return 'unavailable_skill'
                row, first = alt, dict(initial, cd=initial.get('cd', first['cd']))
        training_buffs = ()
        if (not ctx and props.has_root('dmj_s_skills')
                and actor.body.spaceno in tw.rows.get('dmj_single_space', {})):
            delta, training_buffs = p11_dmj.skill_effect(
                tw, actor.body.spaceno, props.snapshot_root('dmj_s_skills', View.OWNER), school, main)
            first = dict(first, cd=max(0.0, first['cd'] + delta))
        jump_payment = None
        roll = row.get('mode') == 'roll'
        locked = None
        panel = None
        replacements = {}
        replaced = None
        growth = None
        cost = 0
        res_cost = 0
        res_gain = 0
        charging = False
        expired_charge = False
        ignore_gcd = False
        same_ids = ()
        field_cues = ()
        if roll:
            jump = tw.get('jump_cost', f'{school}_roll_1')
            if jump['id'] != no or jump['mode'] != row['mode'] or buffs.has(effects, 'fb_roll'):
                return 'invalid_roll'
            target = b''  # rpc_server_jump_cost_by_roll owns QP.
        else:
            panel = special.panel if special else skill_panel.native(tw, school, main)
            for effect in effects.values():
                pairs = effect.row.get('skill_replace') or ()
                replacements.update(zip(pairs[::2], pairs[1::2]))
            replaced = self._active_replacement(main, now)
            variant = _target_variant(first, row)
            distance = _distance_variant(first, row)
            if not panel or (no not in (main, replacements.get(main), self.combo, replaced)
                             and not (failed or (variant or distance) and target)):
                return 'unavailable_skill'
            slot_name = panel.get('skill_slot', '')
            if landing and (slot_name != 'qianjinzhui' or first.get('mode') != 'drop'
                            or first.get('combo') != no):
                return 'unavailable_skill'
            if not (special or slot_name in ('attack', 'big_skill_1', 'fly_skill_1', 'qianjinzhui', 'attack_new')
                    or slot_name.startswith('skill_')):
                return 'unsupported_skill'
            below_level = actor.body.level < max(panel['level'], first.get('learn_level', 0))
            if below_level and not skill_panel.prologue_cast(tw, actor, panel):
                return 'locked_skill'
            if row.get('max_xuli_time'):
                # The prologue temporarily unlocks 811 below learn_level.
                # xuli_skill_first_use requires a learned skill, so only
                # the base tier is available on that temporary button.
                ratio = (row['xuli_damage_per'][0] if below_level else
                         _charge_ratio(player, row, now, tw.get('operation_config', 1)['skill_save_time']))
                if not ratio:
                    return 'invalid_charge'
                row = dict(row, _xuli_ratio=ratio)
            if row.get('target_type') == 3 and not target:
                return 'cast_target_not_visible'
            if target:
                if (row.get('target_type') or 0) == 3:
                    locked = visible_dead_ally(world, player, target)
                    if locked is None:
                        return 'cast_target_not_visible'
                    if not valid_party(player, locked, row):
                        return 'cast_target_party'
                else:
                    locked = visible(world, player, target)
                    error = _cast_error(tw, player, locked, row)
                    if error:
                        return error
                    if distance and math.dist(actor.body.position, locked.body.position) <= distance:
                        return 'cast_target_distance'
                    if variant and (not _matches_living_target(player, locked, row)
                                    or _matches_living_target(player, locked, first)):
                        return 'cast_target_party'
                    if incidental_target(row):
                        target, locked = b'', None
                    elif (not ctx and locked is not actor and locked.entity.kind == 'Avatar'
                            and row.get('type') != 6 and 0 in (row.get('target_party') or (0,))
                            and not (3 in row.get('target_party', ()) and _teammates(world, player, locked))):
                        from . import assassination, lunjian_battle, p11_spar, p11_treasure_guild_war as wars
                        victim = world.players.get(locked.guid)
                        if (not lunjian_battle.battle_for(world, player)
                                and not p11_spar.battle_for(world, player)
                                and not assassination.can_damage(world, player, victim)
                                and not wars.war_pair(world, player, victim)):
                            return 'cast_target_party'
            if row.get('skill_class') == 4 and row.get('magic_ids'):
                from .battle_fields import channel_cues
                if not _matches_living_target(player, locked, row):
                    return 'cast_target_party'
                field_cues = channel_cues(tw, actor, row, now)
                if not field_cues:
                    return 'unsupported_skill'
            release_count = row.get('release_count') or first.get('release_count') or 1
            if type(release_count) is not int or release_count < 1:
                release_count = 1
            charge = self.charges.get(main)
            if release_count > 1 and charge is not None:
                remaining, until = charge
                if remaining > 0 and now <= until:
                    charging = True
                else:
                    self.charges.pop(main, None)
                    expired_charge = remaining > 0
                    charge = None
            ignore_gcd = bool(row.get('ignore_gcd') or first.get('ignore_gcd'))
            same_ids = tuple(sorted(
                (set(_same_cd_ids(first)) | set(_same_cd_ids(row))
                 | set(self.same_cd.get(main, ()))) - {main}))
            if expired_charge:
                self.deadlines[main] = now + first['cd']
                for alias in same_ids:
                    self.deadlines[alias] = now + first['cd']
            # An on-end variant is the follow-up press after the main cast;
            # it has its own row while reusing the main skill's growth data.
            followup = (no == replaced
                        and no in _skill_ids(first.get('skill_change_on_end'), tw))
            if (not followup and (
                    now + 0.2 <= self.deadlines.get(main, -math.inf)
                    or any(now + 0.2 <= self.deadlines.get(alias, -math.inf)
                           for alias in same_ids)
                    or not ignore_gcd and self.common_id != main and now <= self.common_end)
                    or self.pending_cd is not None and not charging
                    and no not in (self.combo, replaced) and not failed):
                return 'cooldown'
            learned = skills.get(main, {}).get('_level')
            if not positive(learned) or not special and main not in skills['slot']:
                return 'unlearned_skill'
            panel_row = panel if special else tw.rows['skill_panel'].get((school, skills['slot'].index(main)))
            # A locked slot displays its default skill, never a saved swap.
            if panel_row is None or (below_level and panel_row != panel):
                return 'locked_skill'
            if not below_level and actor.body.level < panel_row['level']:
                return 'locked_skill'
            growth = (p9_zongpai.effect_row(tw, 'skill_dmg', main, branch, level=learned)
                      if branch > 0 else tw.rows.get('skill_dmg', {}).get(f'{main}_{learned}'))
            if ctx:
                growth, attrs, skill = ctx.inputs(main, skills[main], growth)
            else:
                attrs, skill = player_attrs(actor), skills[main]
                growth = b1_skills_wuxue.intensified_damage(tw, skill, growth)
                if no == main and main in tw.rows.get('skill_intensify', {}) and props.has_root('jump'):
                    from . import qinggong
                    # Jump:342–351. Only the first accepted cast pays. Ordinary
                    # jumps, rolls, combo continuations and fair fights are separate.
                    jump_payment = b1_skills_wuxue.fly_debit(
                        tw, skill, attrs, props.snapshot_root('jump', View.OWNER), now,
                        battle=self.in_battle, fast=bool(player.air.jump_state & qinggong.FAST))
                    if jump_payment is None:
                        return 'insufficient_jp'
            res_cost = _amount(row.get('SCHOOL_RES'))
            if res_cost and attrs.get('SCHOOL_RES', 0) < res_cost:
                return 'insufficient_school_res'
            cost = (mana_cost(growth, skill, attrs, effects)
                    if growth is not None and not continuing else 0)
            if cost > attrs['MP']:
                return 'insufficient_mp'
            if (growth is not None and row.get('type') != 6 and elemental_inputs(attrs, growth)
                    and elements(tw, attrs, growth, config=battle_config(world)) is None):
                player.session.log('protocol', event='damage_component_unavailable',
                                   skill=no, component='PRO_DMG', table='school_c_pro_atk')
            res_gain = int((row.get('SCHOOL_RES_GET') or 0)
                           + (row.get('skill_begin_nuqi') or 0))
            if self.combo is not None and no == self.combo:
                res_gain = int(row.get('SCHOOL_RES_GET') or 0)
        combo = row.get('combo')
        if row.get('combo_mode'):
            combo = _combo_mode(tw, player, row, locked)
            if not combo:
                return 'cast_target_party'
            combo_target = target
        if row.get('atk_type') == 10:
            old_school = props.snapshot_root('base', View.OWNER).get('old_school')
            row = dict(row, _attack_kind=attack_kind(tw, school, old_school))
        in_battle = bool(ctx) or self.in_battle
        additions = buffs.active(effects, now, actor.body.spaceno, battle=in_battle, casting=True)
        if row.get('decontrol') == 1:
            additions = buffs.purge_control(additions)
        p9_guanshan.remove_cast_buffs(additions, special)
        for number in row.get('skill_begin_buff', ()) or ():
            if positive(number):
                buffs.apply(additions, tw, number, now, actor.body.spaceno,
                            battle=in_battle, zongpai_no=branch)
        for buff_id, buff_level in training_buffs:
            buffs.apply(additions, tw, buff_id, now, actor.body.spaceno,
                        level=buff_level, battle=in_battle)

        if jump_payment is not None:
            b1_skills_wuxue.apply_fly_self_buff(tw, skill, additions, now, actor.body.spaceno, in_battle)

        from . import battle_hits
        from .lunjian_battle import duel_for
        suit = battle_hits.cast_suits(world, player, ctx, effects, additions, now, no)
        duel = duel_for(world, player) if suit.restore and not ctx else None

        def debit(state):
            if suit.restore and not ctx and not duel:
                attr = state['attr']
                attr['HP'] = min(attr['HP_MAX'], attr['HP'] + suit.restore)
            if jump_payment is not None:
                state['jump'].update(jump_payment)
            if cost:
                state['attr']['MP'] -= cost
            if res_cost or res_gain:
                value = state['attr'].get('SCHOOL_RES', 0)
                value = min(SCHOOL_RES_MAX, max(0, value - res_cost) + res_gain)
                state['attr']['SCHOOL_RES'] = value

        # Stage release_count before the debit. Failed transactions never
        # consume a charge or expose a newly granted shield in live memory.
        charges = self.charges.copy()
        if not roll and release_count > 1:
            if charging:
                remaining, until = charges[main]
                if remaining > 1:
                    charges[main] = (remaining - 1, until)
                else:
                    del charges[main]
            else:
                charges[main] = (release_count - 1, now + max(first['cd'], 10.0))
        await dismount(world, player, received_at=received_at)
        if ctx:
            if not ctx.apply(additions, debit, suit=suit):
                return 'disabled_cast'
            receipt = None
        else:
            planned = replace(self, pending_cd=main, pending_since=now, duration=first['cd'], charges=charges)
            changed = cost or res_cost or res_gain or jump_payment is not None or (suit.restore and not duel)
            roots = ('attr', 'jump') if jump_payment is not None else ('attr',) if changed else ()
            receipt = await self.commit(world, player, effects=additions, now=now, timers=planned,
                                        edit=debit if changed else None, realtime=True, roots=roots)
            if duel:
                duel.heal(world, player, suit.restore)
            battle_hits.publish_suits(world, player, suit, now)
        if roll:
            self.stop(player, now, received_at=received_at)
            self.common_end, self.common_id = 0, None
        elif not ignore_gcd and panel['skill_slot'] != 'attack':
            self.common_end = now + (row.get('common_cd') or 0) + tw.get('operation_config', 1)['skill_common_cd_time']
            self.common_id = main
        if not continuing:
            self.started_skill = no
        if row.get('max_xuli_time') and not below_level:
            player.b1_skill_runtime.pop('hold', None)
        self.pending_cd, self.duration = main, first['cd']
        self.pending_since, self.charges = now, charges
        self.combo, self.last_tid = combo, tid
        self.failed_combo = row.get('failed_combo')
        # 6206/6207 are self-only landings. They must drop the prior lock.
        successor = tw.rows['skill'].get(f'{combo}_1') if combo else None
        self.combo_target = (combo_target if successor and successor.get('target_party') != (4,)
                             else b'')
        self.combo_until = 0
        if not roll:
            if not ctx:
                b1_skills_wuxue.note_cast(player, no, now)
            if same_ids:
                self.same_cd[main] = same_ids
            ids = _skill_ids(row.get('skill_change_on_start'), tw)
            if ids and row['skill_change_on_start'][0] != 3:
                change_window = max(row.get('skill_change_cd') or 0,
                                    row.get('comb_duration') or 0, 8.0)
                self.replaced_skills[main] = (ids[-1], now + change_window)
        # Allow the configured cue buffer after the skill's common/combination window.
        window = max(row.get('common_cd') or 0, row.get('comb_duration') or 0)
        if field_cues:
            window = max(window, row['skill_time'])
        self.cast = Cast(row, growth, main, tid, player.view.epoch, target,
                         now + window + tw.get('operation_config', 1)['skill_save_time'],
                         yaw=facing(actor, locked, row), zongpai_no=branch, field_cues=field_cues,
                         combo_target=combo_target)
        if getattr(player, 'travel', None):
            player.travel.begin_skill(tw, player, time.monotonic(), target=locked,
                                      received_at=received_at)
        actor.sync(sync_event('Skill'), [self.cast.yaw, list(actor.body.position), b'', 0,
                                         _public_target(player, target), b'', 0, waiting,
                                         no, tid, [], b'', []])
        if waiting:
            with measure_phase('push_ms'):
                await player.session.reply('rpc_combat_skill_begin_succ', dict(skill_tid=tid))
        await finish(world, player, receipt)

    async def tick_unlocked(self, player):
        from . import battle_fields
        if self.room_pushes:
            from . import p11_battlefield
            await p11_battlefield.push_pending(player.session.app.world, player)
        if any(zone.pending for zone in self.fields):
            await battle_fields.dispatch_pending(player.session.app.world, player, time.time())

    async def tick(self, player):
        """Advance local timers under the owner lock. Drain peer effects in tick_unlocked."""
        from . import assassination, battle_fields, battle_rewards, story_monsters
        from .battle_hits import monster_strike, tick_buff_hits
        world, now = player.session.app.world, time.time()
        actor, scene = player.actor, player.actor.body.spaceno
        if scene == battle_rewards.SCENE:
            await battle_rewards.arrive(world, player)
            now = time.time()
        self._expire_cast(player, now)
        await self.restore_life(world, player, now)
        refresh(world, now)
        story_monsters.tick(world, player, now)
        if self.fields:
            await battle_fields.tick(world, player, now)
            if (world.players.get(actor.guid) is not player or player.pending
                    or player.session.state != 'IN_GAME' or actor.body.spaceno != scene):
                return
        await tick_buff_hits(world, player, now)
        battle = assassination.fighting(world, player)
        dungeons = monster_manager(world, player)
        inst = dungeons.instance_for_player(player) if dungeons is not None else None
        pool = (dungeons.private_monster_pool(inst) if inst is not None
                else (*world.monsters.values(), *player.view.private_monsters.values()))
        # TW Target.check_target_in_attack:479 uses attack distances plus
        # the target capsule. find_distance is only acquisition (:321).
        # Move live linked guards via MonsterBody.advance, never widen the
        # skill or use client-supplied transforms to hit a distant target.
        if inst is not None and getattr(inst, 'flow', None):
            inst.flow.notice_linked_wave(inst, player, now)
        for mob in pool:
            body = mob.body
            if body.point.scene != scene or body.retired or body.died is not None:
                continue
            if inst is None or getattr(mob, 'instance_wide', False):
                body.notice(player, mob, now)
            if not (body.hate or body.returning or body.effects or body.taunt_by is not None):
                continue
            if body.advance(world, player, mob, now):
                await monster_strike(world, player, mob, now)
            battle |= (actor.guid in body.hate or body.target == actor.entity.wire_id) and not self.dead
        target = self.target if visible(world, player, self.target) else b''
        effects = buffs.active(self.effects, now, scene, battle=battle)
        from . import battle_hits
        suit = None
        if not self.dead and battle_hits.revealed(self.effects, effects):
            suit = battle_hits.cast_suits(world, player, None, self.effects, effects, now, None)
        if self.suit_pending:
            battle_hits.receive_suits(world, player, effects, now)
            self.suit_pending.clear()
        receipt = await self.commit(world, player, battle=battle, target=target, effects=effects,
                                    realtime=True)
        if suit:
            battle_hits.publish_suits(world, player, suit, now)
        if receipt:
            await finish(world, player, receipt)
        await self.save_dirty(world, player, periodic=True)
