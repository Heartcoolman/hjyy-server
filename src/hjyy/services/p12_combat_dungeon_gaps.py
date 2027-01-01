"""TW 63.1.1.79. Combat reports, formal instance controls and team travel. server-only draft.

Evidence (paths relative to hexm/client unless otherwise noted)
- sync_server_skill.py:524–577 and monster/sync_skill.py:12 send d=[owner_id,
  skill_id, hit_point_key, pos, yaw, targets, extras]. Hit status prefixes,
  positions and client animation results are never used in damage calculations.
  common/combat/combat_net_info.py:115–153,192–204 defines the field tuples.
  skill_helper.py:833–841 sends mf_no and skill_id, not a new entity identity.
  magic_field.py:1021–1035,1058–1071,1110–1117,1149–1160 and component/
  trigger.py:195–256, core.py:157–174,239 define a/d, addtionhit (sic), create,
  finish, effect and target lists. common/property_define/magic_field/arbiter.py:
  42–69 checks the command prefix and monotone counter. magic_field_fire_panel:
  48–56 fires the oldest entry in skill_runtime_data.skill2mf.
- world_boss_service:435, imp_combat:33 and common_belong_team:89–93,136–150
  consume a boss entity id and the first attacking team's public snapshot.
  damage_stat_service:128,407 and team_detail_stat:159,178–179,276–277 use
  damage_stat_conf[1].history_num/favorites_num, damage_stat_spe[id].type_id
  and damage_stat_spe_from_type[type_id].name. They are display sources only.
- instance_reward_consts:15–46, imp_instance:229,271–337, instance_service:386
  and instance_new_mode_select:271–292,315–316 describe set_mode/change_pids
  and fuben_rewards[spaceno].daixin_limint_min/max. battle_state:111–122 reads
  assist_num directly as {pid: {boss_no: count}}, including zero. quick_menu_float:
  875–877 and dungeon_large_scale_enter_apply:157 use fuben_zhuzhan_config[1].
  The ring is leader-only, delayed then repeatable (:131,210,220).
- common/consts/instance_rescue_consts:7–33, imp_dungeon_rescue:15–34 and
  dungeon_rescue_service:17,94–164,193–222,253–299,465–482 define the roles,
  events, fields, screenshot and empty reward handling. dungeon_rescue_guide:33,37
  and dungeon_rescue_wait:15 use instance_rescue[1].delay_time/time_of_duration/
  rescued_count_down. dead_page_new:315,802,852 looks up fuben_game_rule by
  CURRENT SCENE (only key 1 here), not a common rule for all formal instances.
- bot/{fellow_states,inst_states}/state_pause:14,19,49–52, dungeon_rolling_reward:
  87,267–274,519–559,663,1393 and auction_service:313–330,701 distinguish bot
  roll timers from per-lot give_up_info. auction_consts:26–28 assigns 11/12/13.
  space_event_handler_manager:335–357 acknowledges extra_value.id for UIEVENT
  (space_event_consts:56). UI acknowledgements do not finish an instance.
- treasure_player_float:57–64, team_nav_service:13–18 and imp_team_add:17–46
  use team member IDs, scene/id and server positions. conduct_panel:254–258,
  312–321,347 uses five position tags inside team dungeons. wanfa_util:15–28
  checks XZ bossArea polygons. safe_area_manager:120 reads spaces.s*.region.
"""

import asyncio
import math
import random
import time
from time import perf_counter
from collections import defaultdict, deque
from contextlib import nullcontext
from copy import deepcopy
from dataclasses import dataclass, field, replace
from datetime import datetime
from fractions import Fraction

from hjyy.protocol.entity_id import new_id
from hjyy.storage import friends
from hjyy.sync import p12_combat_dungeon as sync
from hjyy.sync.engine import Properties
from hjyy.sync.schema import View
from . import auction, battle_effects, battle_fields, battle_hits, boss_ai, combat, day_play
from . import dungeon, p11_guild_bandit_pve, p11_spar, p11_team, p11_team_stats
from . import team_contract as tc
from .battle_math import within
from .battle_range import in_reach
from .movement import movement_delivery
from .p11_team import owner, pid_of
from .tables import positive
from .tw_contracts import sync_event
from .visibility import Actor, Stationary


SERVER_DRAFT_POLICY = {
    'combat': 'Use the existing paid cast and server pulse clocks. Monster reports acknowledge '
              'an actual strike only. Collision-only children need an authored server binding.',
    'history': 'Keep a capped per-session history at resets. Favorites are local to the client.',
    'cooperation': 'Coalesce multi-target results for a single paid hit into one available activation. '
                   'Tie-break equal HP ratios by entity ID. Never heal outsiders.',
    'rescue': 'Interpret instance_all_id via a reciprocal team_task/fuben_id_to_team_task link. '
              'Only a nearby live team member may help, outside boss combat. Both animation '
              'receipts and server time are required. Save the week with the HP change. '
              'No screenshot upload or item award from client completion packets.',
    'pause': 'Freeze server guidance while manually paused and resume after the configured delay. '
             'Only existing automated participants use bot roll timers.',
    'auction': 'Only concrete boss_jingpai_item probabilities produce local lots. Give-up '
               'cannot choose a winner, debit, grant or repurpose a roll.',
    'mode': 'The five eligible maps use identical daixin_reward/ziqiang_reward IDs. Retain the '
            'existing atomic credit, never grant an unverified extra or duplicate that credit.',
    'position': 'Leader positions belong to the current copy. A private cave is never a public '
                'destination. Team navigation sends a destination, never a teleport.',
}

_RESCUE = 'rpc_instance_rescue_notify'
_MODE = 'rpc_instance_team_reward_mode_notify'
# common/consts/instance_rescue_consts.py:28–31 / instance_reward_consts.py:23–29.
BEGIN_FAILED, REFUSED, NOT_FOUND, TIMED_OUT = 157138, 157139, 157140, 157141
NOT_LEADER, IN_BATTLE, PID_LIMIT, NORMAL_MODE = 104632, 104633, 104631, 104636


def _vec(value):
    return (type(value) in (tuple, list) and len(value) == 3
            and all(type(x) in (int, float) and math.isfinite(x) for x in value))


def _flag(value):
    return type(value) in (bool, int) and value in (0, 1)


def _alive(player):
    return bool(player and not player.combat.dead and owner(player, 'attr')['HP'] > 0)


def _location(player):
    return player.actor.body.spaceno, player.space_id, player.view.epoch


def _instance(world, player):
    """Guard against stale roster entries, a new copy, departure and an in-flight transfer."""
    pid = pid_of(player)
    inst = world.dungeons.instance_for_player(player)
    team = world.teams.by_member.get(pid)
    if (inst is not None and inst.expires_at > world.dungeons.clock() and team and team.tid == inst.team_id
            and world.teams.groups.get(team.tid) is team and pid in team.profiles
            and world.teams.active(pid) is player and inst.member_online.get(pid)
            and player.space_id and world.app.codec.wire(player.space_id) == inst.space_id):
        return inst


async def check_invite(world, player, name, args):
    """Called by team_actions.handle just before its synchronous invitation mutation."""
    pid, target = pid_of(player), args[0]
    if type(target) is not bytes or not target:
        return  # TeamActions already owns the malformed-id response.
    if name == 'team_deal_invite':
        if tc.operation(args[1]) != tc.ACCEPT:
            return
        pid, target = target, pid
    sender, peer = world.teams.active(pid), world.teams.active(target)
    if not sender or not peer or not peer.actor.properties.has_root('player_setting_data'):
        return
    if owner(peer, 'player_setting_data').get('friend_invite_only'):
        if (not await world.app.db.chat(friends.are_friends, sender.session.char.id, peer.session.char.id)
                or world.teams.active(pid) is not sender or world.teams.active(target) is not peer):
            raise tc.Denied(tc.FORBIDDEN)


def damage_source(tw, number):
    """Resolve both client views of one special source, never a multiplier."""
    if type(number) is not int:
        return
    types = tw.rows['damage_stat_spe']
    row = types.get(number) if number > 0 else next(
        (entry for entry in types.values() if entry['type_id'] == number), None)
    if row:
        source = tw.rows['damage_stat_spe_from_type'].get(row['type_id'])
        if source and source['name'] == row['type_name']:
            return row['id'], row['type_id'], source['name']


class Statistics(p11_team_stats.Statistics):
    """Only post-resolution calls reach this object. C2S hits carry no amounts."""
    def __init__(self, manager):
        super().__init__(manager)
        self.history = {}
        self.first_hits = {}
        self.received = {}

    def record(self, player, actor, amount, skill, metric, critical=False, blocked=False):
        pid = pid_of(player)
        if self.book.active(pid) is not player or type(amount) is not int or amount <= 0:
            return
        special = type(skill) is int and skill < 0
        source = damage_source(self.manager.world.tw, skill) if special else None
        if metric not in p11_team_stats.METRICS or special and source is None:
            return
        if metric == 'taken_damage' and actor.entity.kind == 'Monster':
            self.received[pid] = (actor, skill, actor.body.sequence, _location(player))
        if metric == 'damage' and actor.entity.kind == 'Monster':
            self._boss_hit(player, actor)
            self.manager.fields.earned(player, skill)
        if not special:
            return super().record(player, actor, amount, skill, metric, critical, blocked)
        # The original P11 skill_number normalizes negative skill IDs to zero.
        # Special damage uses the negative source column in the same h_ / c_ bags.
        sheet = self._sheet(pid)
        avatar = actor.entity.kind == 'Avatar'
        nickname = (actor.properties.snapshot_root('base', View.OWNER)['nickname'] if avatar
                    else self.manager.world.tw.get('monsters_show', actor.template)['name'])
        record = (metric, amount, source[1], actor.entity.wire_id, 0 if avatar else actor.template,
                  nickname, int(avatar), bool(critical))
        sheet.first = sheet.first or int(self.manager.clock())
        sheet.totals[metric] += amount
        p11_team_stats._detail(sheet.details, record, 'h_')
        self.revisions[pid] += 1
        if sheet.tid and not owner(player, 'damage_stat_data').get('hide_self'):
            for peer in self.book.by_member[pid].profiles:
                other = self.book.active(peer)
                if (peer != pid and other and not owner(other, 'damage_stat_data').get('forbid_sync')
                        and not self.book.blocked(pid, peer)):
                    self.pending[peer].append((sheet.tid, pid, record))

    def _boss_hit(self, player, actor):
        world = self.manager.world
        inst = _instance(world, player)
        if inst and inst.boss_actors.get(actor.template) is actor:
            key = (inst.space_id, actor.entity.wire_id)
            if key not in self.first_hits:
                self.first_hits[key] = p11_guild_bandit_pve._lookup_first(world, player)
            return
        run = world.p11_pve.instance_for_player(player)
        if run and actor.template in run.bosses and run.monsters.get(actor.guid) is actor:
            key = (run.space_id, actor.entity.wire_id)
            if key not in self.first_hits:
                self.first_hits[key] = p11_guild_bandit_pve._lookup_first(world, player, run)
                for entry in tuple(self.first_hits):
                    if entry[0] not in world.dungeons.instances and entry[0] not in world.p11_pve.runs:
                        self.first_hits.pop(entry)

    def clear(self, pid, *, notified=False):
        sheet = self.sheets.get(pid)
        if sheet and sheet.first:
            limit = self.manager.world.tw.get('damage_stat_conf', 1)['history_num']
            self.history.setdefault(pid, deque(maxlen=limit)).append(deepcopy(sheet))
        super().clear(pid, notified=notified)

    def offline(self, pid):
        self.history.pop(pid, None)
        self.received.pop(pid, None)
        super().offline(pid)

    async def first(self, player, eid):
        if type(eid) is not bytes or not eid:
            return
        world = self.manager.world
        actor = combat.visible(world, player, eid)
        if not actor or actor.entity.kind != 'Monster':
            return
        inst = _instance(world, player)
        if inst:
            if inst.boss_actors.get(actor.template) is not actor:
                return
            records = self.first_hits.get((inst.space_id, eid), {})
        elif run := world.p11_pve.instance_for_player(player):
            if not _guest_area(world.tw, player, actor) or not p11_guild_bandit_pve.can_hit(world, player, actor):
                return
            if run.jinling and actor.placement in run.jinling.first:
                records = run.jinling.first[actor.placement]
            elif actor.template in run.bosses:
                records = self.first_hits.get((run.space_id, eid), {})
            else:
                return
        else:
            # No client-selected IDs or snapshots outside this viewer's public encounter.
            public = world.p11_pve.public
            if public is None:
                return
            key = next((key for key, mob in public.actors.items() if mob is actor), None)
            if key is None:
                return
            records = public.first.get(key, {})
        info = {bytes.fromhex(k): dict(v, entity_id=bytes.fromhex(k)) for k, v in records.items()}
        self.manager.send(pid_of(player), 'rpc_combat_get_boss_first_hit_info', eid, info)
        return True


def _targets(rows):
    if type(rows) is not list or not all(type(r) is list and r and type(r[-1]) is bytes for r in rows):
        return None
    ids = [r[-1] for r in rows]
    if len(set(ids)) == len(ids) and all(ids):
        return ids


def _current_cast(player, cast, now):
    state = player.combat
    if (not cast or cast is not state.cast or cast.epoch != player.view.epoch
            or now >= cast.expiry or state.last_tid != cast.tid or not _alive(player)
            or battle_effects.has(state.effects, 'fb_skill')
            or battle_effects.has(state.effects, 'control') and cast.row.get('decontrol') != 1):
        return False
    # Combat.begin:613–617 already charged this cast. A subsequent start_cd
    # belongs to it only if both the main skill and the sequence still match.
    if state.reported_cd == (cast.main, cast.tid):
        return True
    return (state.pending_cd == cast.main and all(now + 0.2 > state.deadlines.get(k, -math.inf)
            for k in (cast.main, *state.same_cd.get(cast.main, ()))))


def _guest_area(tw, player, actor):
    row = tw.get('guild_guest_fuben', 1)
    scene = player.actor.body.spaceno
    if scene != row['space_id'] or actor.template != row['boss_id']:
        return True
    return boss_ai.in_boss_area(tw, scene, actor.template, player.actor.body.position)


async def _collision(manager, player, name, d, now):
    if (type(d) is not list or len(d) != 7 or type(d[0]) is not bytes or not positive(d[1])
            or not _vec(d[3]) or type(d[4]) not in (int, float) or not math.isfinite(d[4])
            or type(d[6]) is not list or not (ids := _targets(d[5])) or not _alive(player)):
        return False
    world, pid = manager.world, pid_of(player)
    if name == 'combat_monster_hit':
        # _monster_strike announces *after* recording a hit; boss_strike announces
        # before it. Neither sets a client arbiter. Never launch a second attack.
        mob = combat.visible(world, player, d[0])
        record = manager.stats.received.get(pid)
        if (not mob or mob.entity.kind != 'Monster' or not record or record[0] is not mob
                or record[1] != d[1] or record[3] != _location(player) or ids != [pid]
                or not _guest_area(world.tw, player, mob)):
            return False
        body = mob.body
        if (body.resolving or body.retired or body.attrs['HP'] <= 0 or now >= body.next_attack
                or battle_effects.has(body.effects, 'fb_skill')):
            return False
        key = d[2].decode('ascii') if type(d[2]) is bytes and d[2].isascii() else d[2]
        point = world.tw.rows['hit_points'].get(key) if type(key) is str else None
        if not point or point['skill_id'] != d[1]:
            return False
        if body.boss_state is not None:
            if (record[2] != body.sequence
                    or not in_reach(world.tw, mob, player.actor, world.tw.get('skill', f'{d[1]}_1'))):
                return False
        elif (not body.point.attack or record[2] + 1 != body.sequence
              or body.point.attack[1]['sid'] != key or body.target != pid
              or not within(body.position, player.actor.body.position, body.point.attack[2], point['height'])):
            return False
        manager.stats.received.pop(pid)
        return True
    cast = player.combat.cast
    if (d[0] != pid or not _current_cast(player, cast, now) or d[1] != cast.row['id']
            or cast.row.get('target_type') == 3 or len(ids) > len(player.view.members) + 1):
        return False
    point = battle_hits._point(world.tw, cast, d[2])
    if not point or point['hit_point'] in cast.points:
        return False
    for eid in ids:
        actor = combat.visible(world, player, eid)
        if not actor:
            return False
        if actor.entity.kind == 'Monster':
            if (actor.body.attrs['HP'] <= 0 or actor.body.retired or actor.body.returning
                    or not _guest_area(world.tw, player, actor)):
                return False
        elif not _alive(world.players.get(actor.guid)):
            return False
    # Reuse exactly one existing paid cast and its consumed-point set. Its
    # scope, resources, target rules, distance, HP and loot remain authoritative.
    data = [d[1], d[2], list(player.actor.body.position), cast.yaw, d[5], cast.target]
    return await battle_hits.report(world, player, (cast.tid + 1, data, {}), now) is None


@dataclass
class Binding:
    zone: battle_fields.Field
    entity: Actor
    location: tuple
    sequence: dict = field(default_factory=dict)
    contacts: dict = field(default_factory=dict)
    effects: set = field(default_factory=set)
    disabled: bool = False
    last_hit: tuple | None = None
    ready: bool = False
    effect: battle_effects.Effect | None = None
    observer: Actor | None = None
    acknowledged: int = 0

    def current(self, player, now):
        if (self.location != _location(player) or player.combat.dead
                or not self.zone.start <= now < self.zone.start + self.zone.row['lifetime']):
            return False
        if self.effect:
            return (player.combat.effects.get(self.effect.row['No']) is self.effect
                    and now < self.effect.start + self.effect.duration)
        return (self.zone.cast.epoch == player.view.epoch
                and self.zone.row['id'] in self.zone.cast.points)

    @staticmethod
    def parse_sequence(action, token):
        if type(token) is not bytes:
            return
        cmd, _, tail = token.partition(b'_')
        if cmd != action or not tail.isdigit() or len(tail) > 10:
            return
        return int(tail)

    def next_sequence(self, action, token):
        value = self.parse_sequence(action, token)
        if value is not None and self.sequence.get(action, -1) < value:
            return value

    def contact_allowed(self, eid, now):
        row = self.zone.row
        count, stamp = self.contacts.get(eid, (0, 0.0))
        limit = row.get('triggerarea_hit_num', 1)
        return (not self.disabled and now - self.zone.start >= row.get('triggerarea_delay', 0)
                and (limit < 0 or count < limit) and now - stamp >= row.get('triggerarea_hit_cd', 0))

    def record_contact(self, eid, now):
        self.contacts[eid] = self.contacts.get(eid, (0,))[0] + 1, now
        self.disabled = bool(self.zone.row.get('triggerarea_disable'))


class Fields:
    """Owner-authorized, server-allocated entities. The cast owns all effect timers."""
    def __init__(self, manager):
        self.manager = manager
        self.world = manager.world
        self.by_owner = defaultdict(dict)
        self.retired = defaultdict(lambda: deque(maxlen=32))

    def bind(self, player, zone, *, effect=None):
        pid = pid_of(player)
        entity = self.world.app.entity('MagicFieldEntity', new_id())
        state = Properties(entity.guid, sync.MAGIC, 1, sync.field_projection(pid, zone))
        actor = Actor(entity, state, Stationary(zone.center, zone.yaw), template=zone.row['no'])
        link = Binding(zone, actor, _location(player), effect=effect)
        if zone.row.get('trigger_mf_id') or zone.row.get('js_effect'):
            # Only entities needed for collision or MFEffect reach same-copy peers.
            other = Properties(entity.guid, sync.MAGIC, 1, sync.field_projection(pid, zone, main=False))
            link.observer = Actor(entity, other, actor.body, template=zone.row['no'])
        self.by_owner[pid][entity.wire_id] = link
        return actor

    def launch(self, player, row, data, now):
        """SkillHelper:807–841 starts a projectile, not a damaging pulse."""
        from . import dungeon_cues
        cast, tw = player.combat.cast, self.world.tw
        if not _current_cast(player, cast, now):
            return 'inactive_magic_cast'
        if any(data[i] != b'' for i in (0, 3, 4, 9)):
            return 'invalid_magic_parent'
        body = player.actor.body
        show = tw.get('school_show', body.school)
        model = show['model_id_2'][show['bodytype'].index(body.body_type)]
        clip = dungeon_cues.timeline(cast.row['id'], model)
        if (row.get('school') != body.school or not clip or not any(
                kind == dungeon_cues.MAGIC and key == str(row['no']) for _, kind, key in clip['events'])):
            return 'unmatched_magic_field'
        if (not cast.target or data[8] != cast.target
                or not combat._visible_target(self.world, player, cast.target, cast.row)):
            return 'invalid_magic_target'
        center = battle_fields._offset_center(row, body.position, cast.yaw)
        cast.points.add(row['id'])
        self.bind(player, battle_fields.Field(cast, row, center, now, (), target_id=cast.target, yaw=cast.yaw))

    def _bounce(self, player, zone, trail, now):
        """MFCoreCircle:612–709. Only an actual hit earns a new launch."""
        row = zone.row
        if (zone.last_targets != frozenset((zone.target_id,)) or len(trail) >= row['launch_times']
                or row.get('launch_damage_type') != 5):
            return
        current = combat.visible(self.world, player, zone.target_id)
        if not current or current.entity.kind != 'Monster':
            return

        def marked(actor):
            effects = battle_effects.active(actor.body.effects, now, actor.body.point.scene, battle=True)
            return any(no in effects for no in row.get('buff_status', ()))

        if row.get('buff_status') and not row.get('launch_no_buff') and not marked(current):
            return
        center = current.body.position
        area = dict(area_type=row['launch_damage_type'], radius=row['launch_damage_type_para'])
        candidates = []
        for member in player.view.members.values():
            mob = member.actor
            eid = mob.entity.wire_id
            if (mob.entity.kind != 'Monster' or eid in trail or mob.body.resolving
                    or not battle_fields.in_area(self.world.tw, center, zone.yaw, area, mob)
                    or combat.visible(self.world, player, eid) is not mob
                    or not combat.valid_party(player, mob, row)
                    or not p11_guild_bandit_pve.can_hit(self.world, player, mob)):
                continue
            distance = math.dist(center, mob.body.position) - battle_fields.collision_radius(self.world.tw, mob)
            candidates.append((not marked(mob), distance, eid))
        if candidates:
            return min(candidates)[2]

    def child(self, player, row, data, now):
        # MFCreateNetInfo:135; MagicField.create_magic_field:887–929 leaves
        # skill_id empty. Both mf_id and creator_id name the server parent.
        pid, uid = pid_of(player), data[0]
        if (type(uid) is not bytes or not uid or data[3] != pid or data[4] != uid
                or type(data[5]) is not int or not _vec(data[6])):
            return 'invalid_magic_parent'
        link = self.by_owner.get(pid, {}).get(uid)
        if not link or link.effect or not link.current(player, now) or link.disabled:
            return 'inactive_magic_parent'
        parent = link.zone
        if (parent.row.get('cs_no') != (row['no'],) or data[5] != (parent.row.get('cs_attach') or 0)
                or row.get('school') != player.actor.body.school
                or not battle_fields._attributed(self.world.tw, row, parent.cast)):
            return 'unmatched_magic_field'
        token = link.next_sequence(b'create', data[10])
        if token is None or b'create' in link.sequence:
            return 'duplicate_magic_field'
        trail = parent.circle_ids
        if parent.row['magic_type'] == 5:
            trail += (parent.target_id,)
            expected = self._bounce(player, parent, trail, now)
        else:
            expected = parent.target_id
        if not expected or data[8] != expected or (data[9] != list(trail) and (trail or data[9] != b'')):
            return 'invalid_magic_target'
        target = combat.visible(self.world, player, expected)
        if (not target or target.entity.kind != 'Monster' or target.body.resolving
                or not combat.valid_party(player, target, row)
                or not p11_guild_bandit_pve.can_hit(self.world, player, target)
                or not trail and not in_reach(self.world.tw, player.actor, target, parent.cast.row)):
            return 'invalid_magic_target'
        # A motor only carries its cue. MFCoreCircle:594 hits its one locked
        # target using the child's own timer, never every nearby monster.
        pulse = row['magic_type'] == 5
        timers = battle_fields._build_timers(row) if pulse else ()
        center = target.body.position if pulse else parent.center
        zone = battle_fields.Field(parent.cast, row, center, now, timers, yaw=parent.yaw,
                                   target_id=expected, creator_id=uid, circle_ids=trail)
        link.sequence[b'create'] = token
        parent.cast.points.add(row['id'])
        self.bind(player, zone)
        if timers:
            player.combat.fields.append(zone)

    def manual(self, player, row, data, now):
        cast = player.combat.cast
        if (not _current_cast(player, cast, now) or row['id'] in cast.points
                or data[8] and data[8] != cast.target):
            return 'inactive_magic_cast'
        if row.get('fromer_skill_trigger'):
            # zongpai_replace_mf[(323004,1/2)] -> 323006/323005. Verify the
            # *input* is that branch's placeholder, never an arbitrary variant.
            number = data[1]
            if type(number) is bytes and number.endswith(b'_1') and number[:-2].isdigit():
                number = int(number[:-2])
            match = self.world.tw.rows['zongpai_replace_mf'].get((number, cast.zongpai_no))
            if (not match or match['replace'] != row['no'] or row.get('use_skill_num') != cast.row['id']
                    or row.get('school') != player.actor.body.school):
                return 'unavailable_magic_replacement'
        elif row['no'] not in (cast.row.get('magic_ids') or ()):
            return 'unmatched_magic_field'
        center = battle_fields._initial_center(self.world, player, row, cast, data)
        if isinstance(center, str):
            return center
        cast.points.add(row['id'])
        zone = battle_fields.Field(cast, row, center, now, (), target_id=cast.target, yaw=cast.yaw)
        self.bind(player, zone)

    def attach(self, player, now):
        # buffs[31282_1].add_magic_ids -> 11350, target-bound collision field.
        # SERVER_DRAFT_POLICY: use authoritative holder coordinates for MOVE_ROUND_TARGET,
        # never a nominal offset interpolated from a client hit packet.
        if player.combat.dead:
            return
        pid = pid_of(player)
        for effect in player.combat.effects.values():
            for number, delay in effect.row.get('add_magic_ids', ()):
                row = self.world.tw.rows['magic_fields'].get(f'{number}_1')
                if (not row or not row.get('trigger_mf_id') or effect.scene != player.actor.body.spaceno
                        or not effect.start + delay <= now < effect.start + min(
                            effect.duration, delay + row['lifetime'])
                        or any(e.effect is effect and e.zone.row['no'] == number
                               for e in self.by_owner.get(pid, {}).values())):
                    continue
                zone = battle_fields.Field(None, row, tuple(player.actor.body.position), effect.start + delay,
                                           (), target_id=pid, yaw=player.actor.body.yaw)
                self.bind(player, zone, effect=effect)

    def peers(self, player, now):
        """Do not reveal fields from other rooms or invisible players/targets."""
        inst = _instance(self.world, player)
        if not inst:
            return
        for uid in inst.members:
            if uid == pid_of(player) or not (links := self.by_owner.get(uid)):
                continue
            peer = self.world.teams.active(uid)
            if (not peer or _instance(self.world, peer) is not inst
                    or combat.visible(self.world, player, uid) is not peer.actor):
                continue
            for eid, other in links.items():
                if other.observer and other.current(peer, now) and not other.disabled:
                    target = other.zone.target_id
                    if target and not combat.visible(self.world, player, target):
                        continue
                    if other.effect:
                        other.zone.center = tuple(peer.actor.body.position)
                    other.observer.body = Stationary(other.zone.center, other.zone.yaw)
                    yield eid, other

    def active(self, player, now):
        self.attach(player, now)
        group = self.by_owner.get(pid_of(player), {})
        for eid, link in tuple(group.items()):
            if not link.current(player, now):
                expired = now >= link.zone.start + link.zone.row['lifetime']
                self._retire(player, eid, link, 'expired_field' if expired else 'inactive_field')
                del group[eid]
                continue
            if link.effect:
                link.zone.center = tuple(player.actor.body.position)
            elif link.zone.timers or link.zone.row.get('magic_type') != 3:
                # Movement.__init__:20 sets an effect target for a motor.
                # Keep the launch pose for the client to animate the trip.
                battle_fields._update_movement(self.world, player, link.zone)
            link.entity.body = Stationary(link.zone.center, link.zone.yaw)
        return group

    def _retire(self, player, eid, link, reason):
        # Bounded owner-local diagnostics. Never retain a cast, actor or request.
        self.retired[pid_of(player)].append((eid, link.zone.row['no'], reason))

    def earned(self, player, skill):
        """zongpai_skills_dec[323101,323201].dj_dec requires a real owner hit.
        One positive recorded point earns one trigger, independent of the number
        of targets. The field itself cannot recursively issue another trigger.
        """
        group = self.by_owner.get(pid_of(player))
        if not group:
            return
        cast, now = player.combat.cast, self.manager.clock()
        if not _current_cast(player, cast, now) or skill != cast.row['id']:
            return
        points = frozenset(point for point in cast.points if positive(point))
        if not points:
            return
        token = cast.tid, points
        for entry in group.values():
            if (entry.zone.row.get('fromer_skill_trigger') and entry.current(player, now)
                    and entry.zone.cast is not cast and entry.zone.cast.row['id'] != skill
                    and entry.last_hit != token):
                entry.last_hit = token
                entry.ready = True

    async def cooperate(self, player, entry, now):
        """Both 323 branches select the lowest HP percentage in the field.
        323005 heals a friend other than self. 323006 targets a monster only.
        """
        zone = entry.zone
        resolved = battle_fields._resolve_cast(self.world.tw, player, zone.cast, zone.row, zone)
        if not resolved or not zone.row.get('hit_hp_min'):
            return False
        sub, point = resolved
        heal = zone.row['damage_calc_type'] == 6
        team = self.world.teams.by_member.get(pid_of(player))
        candidates = []
        for member in player.view.members.values():
            actor = member.actor
            eid = actor.entity.wire_id
            if actor.entity.kind != ('Avatar' if heal else 'Monster'):
                continue
            if not self.valid_target(player, entry, eid):
                continue
            if heal:
                peer = self.world.teams.active(eid)
                if (not team or not peer or peer is player or not peer.lock.locked()
                        or self.world.teams.by_member.get(eid) is not team):
                    continue
                attr = owner(peer, 'attr')
            else:
                attr = actor.body.attrs
            candidates.append((Fraction(attr['HP'], attr['HP_MAX']), eid, actor))
        if not candidates:
            return False
        _, _, target = min(candidates, key=lambda value: value[:2])
        if heal:
            # The base skill is offensive. Use the field's explicit type for
            # formula_player.HEAL_HP, as in battle_fields._resolve_cast for 327001.
            healing = replace(sub, row=dict(sub.row, type=zone.row['damage_calc_type']))
            ally = self.world.players[target.guid]
            return await battle_hits._heal_many(self.world, player, [ally], healing, point, now,
                                                hate_skill=zone.cast.row) is None
        return await battle_hits.strike(self.world, player, [target], sub, point, now) is None

    async def project(self, player, now):
        if not player.actor.properties.has_root('skill_runtime_data'):
            return
        result = {}
        for eid, link in self.active(player, now).items():
            if link.ready:
                key = link.zone.cast.row['id']
                result.setdefault(key, dict(ID=key, ids=[], ts=int(link.zone.start)))['ids'].append(eid)
        if result != owner(player, 'skill_runtime_data')['skill2mf']:
            def update(data):
                data['skill_runtime_data']['skill2mf'] = result

            if combat.live_edit(self.world, player, ('skill_runtime_data',), update):
                await self.world.flush_owner(player)
            else:
                await self.manager.commit(player, update)

    def valid_target(self, player, link, eid, *, phase=None):
        zone = phase or link.zone
        actor = combat.visible(self.world, player, eid)
        if not actor or not combat.valid_party(player, actor, zone.row):
            return
        if actor.entity.kind == 'Monster':
            if (actor.body.attrs['HP'] <= 0 or actor.body.resolving or actor.body.retired
                    or actor.body.returning or not _guest_area(self.world.tw, player, actor)
                    or not p11_guild_bandit_pve.can_hit(self.world, player, actor)):
                return
        elif not _alive(self.world.players.get(actor.guid)):
            return
        if battle_fields._inside(self.world, zone, actor):
            return actor

    async def contacts(self, player, link, command, args, group, now):
        zone, row = link.zone, link.zone.row
        if command == 'mf_collide':
            _, uid, pos, seq = args
            if type(uid) is not bytes:
                return 'invalid_collision_id'
            target = group.get(uid)
            if not target and row.get('trigger_mf_id'):
                target = next((other for eid, other in self.peers(player, now) if eid == uid), None)
            token = link.next_sequence(b'create', seq)
            if (token is None or not _vec(pos) or not target or target is link or target.disabled
                    or target.zone.row['no'] not in row.get('trigger_mf_id', ())
                    or not row.get('triggerarea_magic') or not link.contact_allowed(uid, now)):
                return 'invalid_collision'
            # MFTriggerCollide._cal_trigger_pos:258+ client position is cosmetic.
            if (not _overlaps(zone, target.zone)
                    or now - target.zone.start < target.zone.row.get('triggerarea_delay', 0)):
                return 'collision_outside_area'
            link.sequence[b'create'] = token
            link.record_contact(uid, now)
            if row.get('triggerarea_disable_both'):
                link.disabled = target.disabled = True
            return None
        _, no, level, caster, creator, uid, buff, point, seq, pos = args
        token = link.next_sequence(b'addtionhit', seq)
        if (token is None or caster != pid_of(player) or creator != link.entity.entity.wire_id
                or not positive(no) or no != row['no'] or not positive(level) or level != row['level']
                or not _vec(pos) or type(uid) is not bytes or not link.contact_allowed(uid, now)
                or type(buff) is not int or type(point) is not int or not (buff or point)):
            return 'invalid_contact'
        actor = self.valid_target(player, link, uid)
        if actor is None:
            return 'invalid_contact_target'
        if (buff, point) != (row.get('triggerarea_buff', 0), row.get('triggerarea_hitpoint', 0)):
            kind = (1 if actor.entity.kind == 'Avatar' else
                    {'BOSS': 0, 'ELITE': 3}.get(actor.body.point.template.get('base_type'), 2))
            if buff or (kind, point) not in row.get('triggerarea_hitpoint_target_type', ()):
                return 'contact_effect_mismatch'
        if (row.get('triggerarea_radius') and
                math.dist(zone.center, actor.body.position) > row['triggerarea_radius']):
            return 'contact_outside_area'
        # trigger.py:164–173 checks the target's buffs, not the caster's.
        effects = (actor.body.effects if actor.entity.kind == 'Monster'
                   else self.world.players[actor.guid].combat.effects)
        if (any(key not in effects for key in row.get('need_buff', ()))
                or any(key in effects for key in row.get('without_buff', ()))):
            return 'contact_buff_condition'
        # 905001_1.triggerarea_hitpoint -> 905_1_90501, pct0_no_dmg=1.
        # Run a verified functional contact once through the existing code.
        # Never turn a supplied point into extra damage or grant a raw buff ID.
        cue = battle_hits._point(self.world.tw, zone.cast, point) if point else None
        if point and (not cue or cue.get('damage_pct') or point in zone.cast.points):
            return 'invalid_contact_point'
        if actor.entity.kind != 'Monster':
            return 'invalid_contact_kind'
        if buff:
            definition = self.world.tw.rows['buffs'].get(f'{buff}_1')
            if (not definition or row.get('use_skill_num') != zone.cast.row['id']
                    or definition['No'] != row.get('triggerarea_buff')):
                return 'invalid_contact_buff'
        link.sequence[b'addtionhit'] = token
        link.record_contact(uid, now)
        if buff:
            effect = {'no': definition['No'], 'level': definition['level']}
            await battle_fields._apply_mob_buff(self.world, player, zone, actor, effect, 0, now)
        if cue:
            zone.cast.points.add(point)
            await battle_hits._functional_hit(self.world, player, [actor], zone.cast, cue, now)
        return None

    async def report(self, player, name, args, now):
        link = None

        def reject(reason, number=None):
            # Only catalog IDs resolved from the owner's server bindings.
            details = {}
            if link:
                details.update(field_no=link.zone.row['no'], pulse=link.zone.index,
                               acknowledged=link.acknowledged)
                if link.zone.cast:
                    details['skill'] = link.zone.cast.row['id']
            elif number is not None:
                details['field_no'] = number
            player.session.log('protocol', event='p12_combat_dungeon_rejected',
                               rpc_name=name, reason=reason, **details)
            return False

        if not _alive(player) or battle_effects.has(player.combat.effects, 'fb_skill'):
            return reject('caster_disabled')
        group = self.active(player, now)
        if name == 'mf_trigger_hit_by_skill':
            keys, = args
            if type(keys) is not list or len(keys) != 1 or not positive(keys[0]):
                return reject('invalid_trigger')
            link = min((item for item in group.values() if item.ready),
                       key=lambda item: item.zone.start, default=None)
            if not link or link.zone.cast.row['id'] != keys[0]:
                return reject('trigger_not_ready')
            link.ready = False
            resolved = await self.cooperate(player, link, now)
            await self.project(player, now)
            return resolved or reject('trigger_unresolved')
        if name in ('mf_collide', 'mf_hit_none'):
            data = args
        else:
            data = args[-1]
            if type(data) is not list or len(data) != {
                    'mf_hit': 6, 'mf_finish': 3, 'mf_effect': 4,
                    'mf_addition_create_hitpoint_or_buff': 10}[name]:
                return reject('invalid_shape')
        if type(data[0]) is not bytes or not data[0]:
            return reject('invalid_field_id')
        link = group.get(data[0])
        if not link:
            for eid, number, why in reversed(self.retired.get(pid_of(player), ())):
                if data[0] == eid:
                    return reject(why, number)
            return reject('unknown_field')
        if link.effect and name != 'mf_collide':
            return reject('collision_only')
        zone = link.zone
        if name in ('mf_collide', 'mf_addition_create_hitpoint_or_buff'):
            error = await self.contacts(player, link, name, data, group, now)
            return reject(error) if error else True
        if name == 'mf_finish':
            if link.next_sequence(b'finish', data[1]) is None or not _vec(data[2]):
                return reject('invalid_finish')
            if zone.index != len(zone.timers) or zone.row.get('fromer_skill_trigger'):
                return reject('unfinished_field')
            self._retire(player, data[0], link, 'finished_field')
            del group[data[0]]
            return True
        if name == 'mf_effect':
            _, effect, target, source = data
            expected = zone.row.get('js_effect')
            if (type(expected) is not str or not expected or type(effect) is not bytes or effect != expected.encode()
                    or not zone.index and zone.timers and now < zone.start + zone.timers[0]
                    or type(target) is not bytes or type(source) is not bytes):
                return reject('invalid_effect')
            kind = zone.row.get('js_effect_type')
            if kind == 1:
                if source != data[0] or not self.valid_target(player, link, target):
                    return reject('invalid_effect_target')
            elif kind == 2:
                if target or not self.valid_target(player, link, source):
                    return reject('invalid_effect_source')
            elif target or source:
                return reject('unexpected_effect_target')
            key = (target, source, zone.index)
            if key in link.effects:
                return reject('duplicate_effect')
            link.effects.add(key)
            # sync_consts:101 FLAG_PLAYER_OTHER, sync_mf_effect:12–21. Use only
            # the table's path. The caster already ran the local effect.
            payload = {'mf_id': link.entity.entity.wire_id, 'effect': expected}
            if target:
                payload['target'] = target
            if source:
                payload['source'] = source
            player.actor.sync(sync_event('MFEffect'), payload, owner=False)
            return True
        reason = await self._pulse(player, link, name, args, data, now)
        return reject(reason) if reason else True

    async def _pulse(self, player, link, name, args, data, now):
        # MagicField.on_hit:1021–35 numbers only hits. MFCoreDamage:228–42
        # sends raw candidates on a miss without advancing the hit counter.
        zone = link.zone
        hit = name == 'mf_hit'
        if hit:
            token = link.parse_sequence(b'hit', args[0])
            if token is None:
                return 'invalid_hit_sequence'
            if token <= link.sequence.get(b'hit', -1):
                return 'replayed_hit_sequence'
            ids = _targets(data[4])
            if (not _vec(data[2]) or type(data[3]) not in (int, float) or not math.isfinite(data[3])
                    or not ids or type(data[5]) is not dict):
                return 'invalid_hit_payload'
            if (not positive(data[1]) or data[1] != zone.row['no']
                    and (not zone.changed_row or data[1] != zone.changed_row['no'])):
                return 'field_number_mismatch'
        else:
            ids = data[1]
            if (type(ids) is not list or not all(type(eid) is bytes for eid in ids)
                    or len(set(ids)) != len(ids)):
                return 'invalid_candidates'

        def matching_receipt():
            for index, (number, targets) in zone.receipts.items():
                # Nonempty receipts get a miss snapshot only on a complete
                # kill. Require a recorded victim among the raw candidates.
                # Either acknowledgement consumes the same receipt once.
                if (not hit and index in zone.miss_candidates
                        and (not targets or not targets.isdisjoint(ids))
                        and zone.miss_candidates[index].issuperset(ids)):
                    return index
                if hit and number == data[1] and targets.issuperset(ids):
                    return index

        index = matching_receipt()
        if index is None:
            due = (zone.index < len(zone.timers) and now >= zone.start + zone.timers[zone.index]
                   and any(f is zone for f in player.combat.fields))
            if not due:
                if not hit and zone.miss_candidates:
                    return 'candidate_outside_area'
                if zone.receipts:
                    return 'pulse_target_mismatch' if hit else 'nonempty_pulse'
                if zone.index and zone.index == link.acknowledged:
                    return 'duplicate_pulse'
                return 'pulse_not_due' if zone.index < len(zone.timers) else 'no_pulse'
            row = zone.pulse_row()
            phase = zone if row is zone.row else replace(zone, row=row)
            from . import p11_battlefield
            groups = p11_battlefield.field_targets(self.world, player, phase, now)
            def opponents():
                if groups is not None:
                    return groups[1]
                return battle_fields._field_mobs(self.world, player, phase)

            if hit:
                if data[1] != row['no']:
                    return 'wrong_field_phase'
                targets = [self.valid_target(player, link, eid, phase=phase) for eid in ids]
                if not all(targets):
                    return 'invalid_hit_target'
                mobs = {a.entity.wire_id for a in targets if a.entity.kind == 'Monster'}
                if row.get('damage_calc_type') in (1, 2, 3) and (mobs or groups is not None):
                    chosen = {actor.entity.wire_id for actor in opponents()}
                    if not chosen.issuperset(ids if groups is not None else mobs):
                        return 'target_not_selected'
            else:
                if ids and not battle_fields.raw_candidates(self.world, player, phase).issuperset(ids):
                    return 'candidate_outside_area'
                if (0 in (row.get('target_party') or ())
                        and (battle_fields.duel_target(self.world, player, phase)
                             or opponents())):
                    return 'nonempty_pulse'
            await battle_fields.fire_due(self.world, player, zone, now)
            index = matching_receipt()
            if index is None:
                return 'pulse_unconfirmed'
        del zone.receipts[index]
        zone.miss_candidates.pop(index, None)
        if hit:
            link.sequence[b'hit'] = token
        link.acknowledged += 1


def _overlaps(a, b):
    """Local XZ collision of authored circular/box trigger volumes, never RPC geometry."""
    if not _vec(a.center) or not _vec(b.center):
        return False
    if (radius := a.row.get('triggerarea_radius')):
        return math.dist(a.center, b.center) <= radius + (b.row.get('triggerarea_radius') or 0)
    dims = a.row.get('triggerarea_cube_param1')
    if not dims:
        return False
    dx, dy, dz = (x - y for x, y in zip(b.center, a.center))
    low, high = a.row['triggerarea_cube_param2']
    c, s = math.cos(a.yaw), math.sin(a.yaw)
    return (low <= dy <= high and abs(dx * s + dz * c) <= dims[0] / 2
            and abs(dx * c - dz * s) <= dims[1] / 2)


class TeamManager(p11_team.Manager):
    """Compose existing Teams projection, per-session delivery and authoritative metrics."""

    def __init__(self, world, *, clock=time.time):
        super().__init__(world, clock=clock)
        self.stats = Statistics(self)
        self.fields = Fields(self)
        self.markers = {}
        self.modes = {}
        self.attend = {}
        self.notices = defaultdict(deque)

    def remember_field(self, player, zone, data):
        # Called only after battle_fields._register has attached this exact object.
        # data[0] can denote the *parent*. It cannot become a new server entity id.
        if (any(zone is entry for entry in player.combat.fields)
                and _current_cast(player, zone.cast, zone.start)
                and battle_fields._attributed(self.world.tw, zone.row, zone.cast)):
            return self.fields.bind(player, zone)

    def register_manual_field(self, player, row, data, now):
        return self.fields.manual(player, row, data, now)

    def field_candidates(self, player):
        now = self.clock()
        group = self.fields.active(player, now)
        actors = {item.entity.guid: item.entity for item in group.values() if not item.effect or not item.disabled}
        if self.fields.by_owner:
            actors.update({other.observer.guid: other.observer for _, other in self.fields.peers(player, now)})
        return actors

    def notify(self, player, name, *args, guard=None):
        """Keep delayed replies private to this session, roster and scene incarnation."""
        uid = pid_of(player)
        if self.book.active(uid) is player:
            self.notices[uid].append((player, self.book.by_member.get(uid), _location(player),
                                      name, args, guard))

    async def deliver(self, player):
        await super().deliver(player)
        uid = pid_of(player)
        queue = self.notices.get(uid)
        if not queue:
            return
        async with movement_delivery(player.session):
            while queue and self.book.active(uid) is player:
                peer, team, scope, name, args, guard = queue.popleft()
                if (peer is player and self.book.by_member.get(uid) is team and scope == _location(player)
                        and (guard is None or guard())):
                    await player.session.reply(name, *args)

    def _mode(self, team):
        pair = self.modes.get(team.tid)
        if pair:
            leader, data = pair
            if team.leader == leader and all(p in team.profiles for p in data['pids']):
                return data
            self.modes.pop(team.tid)

    def project(self, pid, snapshot):
        super().project(pid, snapshot)
        team = self.book.by_member.get(pid)
        if not team:
            return
        if mode := self._mode(team):
            snapshot['task_data']['inst_rw_md'] = deepcopy(mode)
        if (entry := self.markers.get(team.tid)) and (player := self.book.active(pid)):
            inst, positions = entry
            if _instance(self.world, player) is inst:
                snapshot['task_data']['notify_position'] = deepcopy(positions)

    async def tick_locked(self, player):
        pid = pid_of(player)
        if self.book.active(pid) is not player:
            return
        await super().tick_locked(player)
        if self.book.active(pid) is not player:
            return
        now = self.clock()
        self._prune()
        if pid in self.fields.by_owner:
            await self.fields.project(player, now)
            if not self.fields.by_owner.get(pid):
                self.fields.by_owner.pop(pid, None)
        await self.world.dungeons.player_tick(player, now)
        if self.notices.get(pid):
            await self.deliver(player)

    def _prune(self):
        for key, (team, sender, recipient, scope, end) in list(self.attend.items()):
            if (self.book.clock() >= end or self.book.active(key[0]) is not sender
                    or self.book.active(key[1]) is not recipient or _location(sender) != scope
                    or not self._traveller(recipient) or not self._destination(sender)
                    or any(self.book.by_member.get(uid) is not team for uid in key)):
                del self.attend[key]
        for tid in tuple(self.modes):
            if tid not in self.book.groups:
                del self.modes[tid]

    def offline(self, player):
        super().offline(player)
        pid = pid_of(player)
        self.fields.by_owner.pop(pid, None)
        self.fields.retired.pop(pid, None)
        self.notices.pop(pid, None)
        for key in list(self.attend):
            if pid in key:
                del self.attend[key]
        self.world.dungeons.clear_player(player)

    def mark(self, player, name, args):
        pid = pid_of(player)
        team = self.book.by_member.get(pid)
        inst = _instance(self.world, player)
        if (not inst or not _alive(player) or team.leader != pid
                or args and (type(args[0]) is not int or not 1 <= args[0] <= 5)):
            return False
        if team.tid in self.markers and self.markers[team.tid][0] is not inst:
            self.markers.pop(team.tid)
        positions = self.markers.setdefault(team.tid, (inst, {}))[1]
        if name == 'team_notify_position_set':
            pos = player.actor.body.position
            if not _vec(pos):
                return False
            positions[args[0]] = list(map(float, pos))
        elif args:
            positions.pop(args[0], None)
        else:
            positions.clear()
        if not positions:
            self.markers.pop(team.tid)
        self.book.broadcast(team)
        return True

    def _destination(self, player):
        tw, scene = self.world.tw, player.actor.body.spaceno
        if not _alive(player) or not _vec(player.actor.body.position):
            return
        # Only the public activity map is a destination. The player's private
        # cave (1035) can be a departure point, never the requested destination.
        if scene == tw.get('treasure_hunting', 0)['gameplay_space_no']:
            return scene, self.book.profile(pid_of(player))['space_id'], list(player.actor.body.position)

    def _traveller(self, player):
        if not _alive(player):
            return False
        if player.actor.body.spaceno == 1035:
            # Only a player still inside their own cave may navigate back out.
            return (player.space_id == player.session.char.id and any(
                p11_spar._inside(player.actor.body.position, row['region_coordinate'])
                for row in self.world.tw.rows['spaces.s1035.region'].values() if row['region_type'] == 4))
        return p11_team.ordinary(self.world, player) or bool(self._destination(player))

    def travel(self, player, name, args):
        self._prune()
        pid, target = pid_of(player), args[0]
        team = self.book.by_member.get(pid)
        if (not team or type(target) is not bytes or target == pid
                or self.book.by_member.get(target) is not team
                or not (peer := self.book.active(target)) or self.book.blocked(pid, target)):
            return False
        if name == 'team_reply_attend':
            if not _flag(args[1]) or (target, pid) not in self.attend:
                return False
            del self.attend[target, pid]
            self.notify(peer, 'rpc_team_reply_attend', 0, pid, int(args[1]))
        elif name == 'team_request_attend':
            dest = self._destination(player)
            if not dest or not self._traveller(peer) or (pid, target) in self.attend:
                return False
            end = self.book.clock() + self.book.rules['assist_timeout']
            entry = team, player, peer, _location(player), end
            self.attend[pid, target] = entry
            self.notify(peer, 'rpc_team_request_attend', 0, pid, *dest,
                        guard=lambda: self.attend.get((pid, target)) is entry and self.book.clock() < end
                        and self.book.active(pid) is player and self.book.by_member.get(pid) is team
                        and self._destination(player) is not None)
        else:
            dest = self._destination(peer)
            if not dest or not self._traveller(player):
                return False
            scope = _location(peer)
            self.notify(player, 'rpc_team_attend_to', 0, target, *dest,
                        guard=lambda: self.book.active(target) is peer and self.book.by_member.get(target) is team
                        and _location(peer) == scope and self._destination(peer) is not None)
        return True

    async def setting(self, player, value):
        if not _flag(value):
            return False
        key = 'player_setting_data'
        current = owner(player, key) if player.actor.properties.has_root(key) else {}
        if current.get('friend_invite_only', 0) != value:
            await self.commit(player, lambda d: d.setdefault(key, {}).update(friend_invite_only=int(value)))
        return True


@dataclass
class Rescue:
    inst: dungeon.DungeonInstance
    caller: object
    location: tuple
    deadline: float
    offers: dict = field(default_factory=dict)
    rescuer: object = None
    helper_location: tuple = ()
    ready_at: float = 0
    receipts: set = field(default_factory=set)
    committing: bool = False


def _portrait(player, *, helper):
    base, views = owner(player, 'base'), owner(player, 'equip_views')
    return {'pid': pid_of(player), 'hostnum' if helper else 'host_num': base['server_hostnum'],
            'body_type': base['body_type'], 'school': base['school'],
            'equip_views': {str(item['index']): no for no, item in views.get('dress_views', {}).items()},
            'dress_pos': {str(k): v for k, v in views.get('dress_pos', {}).items()
                          if k in views['dress_views']},
            'standing_version': views.get('standing_version', 0)}


def supports_rescue(tw, scene):
    """Reciprocal table match only. Scene 38 itself is not a formal team dungeon."""
    mapping = tw.rows['fuben_id_to_team_task'].get(scene)
    return bool(mapping and mapping['No'] in tw.get('instance_rescue', 1)['instance_all_id']
                and tw.rows['team_task'].get(mapping['No'], {}).get('fuben_id') == scene)


def revive_blocked(tw, inst, elapsed):
    rule = tw.rows['fuben_game_rule'].get(inst.spaceno, {})
    if elapsed < rule.get('fuhuo_delay', 0):
        return True
    fighting = inst.boss_in_combat or any((m.body.target or m.body.hate)
                                          for m in inst.boss_actors.values() if m.body.died is None)
    mode = rule.get('boss_jinzhi_fuhuo', tw.rows['scene_info'].get(inst.spaceno, {}).get('boss_jinzhi_fuhuo'))
    return bool(inst.wipe_in_progress or (fighting and (mode == 3 or rule.get('fuhuo_battle') == 0)))


class Rescues:
    def __init__(self, manager):
        self.manager, self.world = manager, manager.world
        self.pending = {}
        self.attempts = {}

    @property
    def config(self):
        return self.world.tw.get('instance_rescue', 1)

    def send(self, player, event, code=0, data=None, *, guard=None):
        self.world.p11_team.notify(player, _RESCUE, event, code, data or {}, guard=guard)

    def release(self, item, error=None):
        if item.committing:
            return
        for uid in (pid_of(item.caller), *item.offers):
            if self.pending.get(uid) is item:
                self.pending.pop(uid)
        if item.rescuer and self.pending.get(pid_of(item.rescuer)) is item:
            self.pending.pop(pid_of(item.rescuer))
        if error:
            self.send(item.caller, 'rescuer_reply', error)
            if item.rescuer:
                self.send(item.rescuer, 'rescuer_begin', error)

    def clear(self, player):
        pid = pid_of(player)
        if item := self.pending.get(pid):
            if player is item.caller or player is item.rescuer:
                self.release(item, BEGIN_FAILED)
            elif pid in item.offers:
                del self.pending[pid]
                del item.offers[pid]
                if not item.offers:
                    self.release(item, NOT_FOUND)

    def valid(self, item, now):
        caller = item.caller
        if (now >= item.deadline or _location(caller) != item.location
                or _instance(self.world, caller) is not item.inst
                or not caller.combat.dead or owner(caller, 'attr')['HP'] != 0
                or not owner(caller, 'base').get('dead_client_info')
                or item.inst.finish_at is not None or item.inst.expires_at <= now
                or any(battle_effects.has(caller.combat.effects, k) for k in ('fb_revive', 'cannot_revive'))):
            return False
        week = dungeon.weekly_reset_ts(now)
        return caller.actor.properties.snapshot_root('instance_data', View.STORE).get('rescued_week', 0) < week

    def possible(self, item, peer):
        if (not _alive(peer) or peer is item.caller or _instance(self.world, peer) is not item.inst
                or peer.combat.in_battle or peer.combat.forbid_move
                or self.world.teams.blocked(pid_of(item.caller), pid_of(peer))):
            return False
        return math.dist(peer.actor.body.position, item.caller.actor.body.position) <= self.world.teams.rules[
            'critical_distance']

    def tick(self, player, inst, now):
        pid = pid_of(player)
        if item := self.pending.get(pid):
            if not item.committing and (not self.valid(item, now)
                    or item.rescuer and not self.possible(item, item.rescuer)):
                self.release(item, TIMED_OUT if now >= item.deadline else BEGIN_FAILED)
            return
        if not inst or not player.combat.dead or not supports_rescue(self.world.tw, inst.spaceno):
            return
        key = inst.space_id, pid
        config = self.config
        if (key in self.attempts or config['seek_help_num'] != 1 or revive_blocked(self.world.tw, inst, 0)):
            return
        item = Rescue(inst, player, _location(player), now + config['request_for_help_count_down'])
        if not self.valid(item, now) or not self.candidates(item):
            return
        # SERVER_DRAFT_POLICY: one roll per copy, indexed by the stored death count.
        rates = config['trigger_probability']
        deaths = player.actor.properties.snapshot_root('instance_data', View.STORE).get('deaths', 0)
        self.attempts[key] = now
        if self.manager.rng.random() * 100 >= rates[min(max(0, deaths - 1), len(rates) - 1)]:
            return
        self.pending[pid] = item
        self.send(player, 'check_confirm', guard=lambda: self.pending.get(pid) is item)

    def candidates(self, item):
        candidates = {}
        for uid in item.inst.slots:
            if not uid or uid in self.pending:
                continue
            peer = self.world.teams.active(uid)
            if self.possible(item, peer):
                candidates[uid] = peer
                if len(candidates) >= min(self.config['push_the_player_num'],
                                          self.config['number_of_pushing_players']):
                    break
        return candidates

    def confirm(self, player, name, flag, now):
        pid = pid_of(player)
        item = self.pending.get(pid)
        caller = name == 'instance_rescue_confirm'
        if not _flag(flag) or not item:
            if caller:
                self.send(player, 'check_confirm_success', NOT_FOUND)
            return False
        if item.committing or item.rescuer:
            return False
        if not self.valid(item, now):
            self.release(item, TIMED_OUT)
            return False
        if caller:
            if item.caller is not player or item.offers:
                return False
            if not flag:
                self.release(item)
                return True
            item.offers = self.candidates(item)
            if not item.offers:
                self.release(item, NOT_FOUND)
                return False
            item.deadline = now + self.config['rescued_count_down']
            self.send(player, 'check_confirm_success')
            for uid, peer in item.offers.items():
                self.pending[uid] = item
                self.send(peer, 'rescuer_confirm', guard=lambda key=uid: key in item.offers
                          and self.pending.get(key) is item)
            return True
        if item.offers.get(pid) is not player:
            return False
        if not flag or not self.possible(item, player):
            del item.offers[pid]
            del self.pending[pid]
            if not item.offers:
                self.release(item, REFUSED if not flag else BEGIN_FAILED)
            return not flag
        for uid in item.offers.keys() - {pid}:
            self.pending.pop(uid, None)
        item.offers.clear()
        item.rescuer, item.helper_location = player, _location(player)
        item.ready_at = now + self.config['delay_time'] + self.config['time_of_duration']
        item.deadline = now + self.config['countdown_to_resurrection']
        self.send(item.caller, 'rescuer_reply', data=_portrait(player, helper=True),
                  guard=lambda: self.pending.get(pid) is item)
        self.send(player, 'rescuer_begin', data=_portrait(item.caller, helper=False),
                  guard=lambda: self.pending.get(pid) is item)
        return True

    async def complete(self, player, role, image_url, now):
        """Both player locks are held in GUID order. No network work before commitment."""
        item = self.pending.get(pid_of(player))
        if (not item or not item.rescuer or item.committing or type(role) is not int
                or role not in (0, 1) or (item.caller, item.rescuer)[role] is not player
                or type(image_url) not in (bytes, str) or now < item.ready_at):
            return False
        started = self.attempts.get((item.inst.space_id, pid_of(item.caller)))
        if (started is None or not self.valid(item, now) or _location(item.rescuer) != item.helper_location
                or not self.possible(item, item.rescuer)
                or revive_blocked(self.world.tw, item.inst, now - started)):
            self.release(item, TIMED_OUT if now >= item.deadline else BEGIN_FAILED)
            return False
        if role in item.receipts:
            return False
        item.receipts.add(role)
        if len(item.receipts) != 2:
            return True
        item.committing = True
        # A cancelled network reader can race an already committed SQLite write.
        # Keep both participant locks until the live death flag also agrees.
        task = asyncio.create_task(self._recover(item, now))
        cancelled = False
        try:
            while not task.done():
                try:
                    await asyncio.shield(task)
                except asyncio.CancelledError:
                    cancelled = True
            task.result()
            if cancelled:
                raise asyncio.CancelledError
        except BaseException:
            item.receipts.discard(role)
            raise
        finally:
            item.committing = False
            if not item.caller.combat.dead:
                self.release(item)
        return True

    async def _recover(self, item, now):
        # dead_revive[1].i_hp_ratio/i_mp_ratio/i_invincible_time and
        # revive_consts.REVIVE_BUFF=11, as in revive.py. The private
        # week stamp and HP must be one SQLite revision. Never retain the URL.
        world, player = self.world, item.caller
        state = player.combat
        row = world.tw.get('dead_revive', 1)
        effects = state.effects.copy()
        battle_effects.apply(effects, world.tw, 11, now, item.inst.spaceno, duration=row['i_invincible_time'])
        week = dungeon.weekly_reset_ts(now)

        def restore(data):
            attrib = data['attr']
            inst = data['instance_data']
            if attrib['HP'] != 0 or not data['base']['dead_client_info'] or inst.get('rescued_week', 0) >= week:
                raise ValueError('Expired rescue')
            attrib['HP'] = max(1, attrib['HP_MAX'] * row['i_hp_ratio'] // 100)
            attrib['MP'] = attrib['MP_MAX'] * row['i_mp_ratio'] // 100
            data['base']['dead_client_info'] = {}
            inst['rescued_week'] = week

        receipt = await state.commit(world, player, effects=effects, battle=False, target=b'', edit=restore,
                                     operation=f'p12:rescue:{week}:{item.inst.space_id.hex()}')
        state.dead = False
        actor = player.actor
        actor.stop_run(time.monotonic(), landing=True)
        actor.sync(sync_event('Revive'), dict(pos=list(actor.body.position), yaw=float(actor.body.yaw)))
        self.send(player, 'rescue_success')
        self.send(item.rescuer, 'rescue_success')
        await combat.finish(world, player, receipt)


def _started(row, key, now):
    stamp = row.get(key)
    return not stamp or now >= datetime(*stamp, tzinfo=day_play.TZ).timestamp()


class DungeonManager(dungeon.DungeonManager):
    def __init__(self, world, *, clock=time.time, monotonic=time.monotonic, rng=random):
        super().__init__(world)
        self.clock, self.monotonic, self.rng = clock, monotonic, rng
        self.rescues = Rescues(self)
        self.rings = {}
        self.pauses = {}
        self.callbacks = {}
        self.auctions = {}
        self.auction_views = {}
        self.drawn = set()
        self.roll_locks = {}

    def clear_player(self, player):
        pid = pid_of(player)
        self.rescues.clear(player)
        self.pauses.pop(pid, None)
        self.callbacks.pop(pid, None)
        self.auction_views.pop(pid, None)

    def on_player_offline(self, player):
        self.clear_player(player)
        super().on_player_offline(player)

    async def _reset_wipe(self, inst):
        await super()._reset_wipe(inst)
        hits = self.world.p11_team.stats.first_hits
        for actor in inst.boss_actors.values():
            if actor.body.died is None and not actor.body.hate:
                hits.pop((inst.space_id, actor.entity.wire_id), None)

    async def _leave_instance_locked(self, player, inst, *, reason='dungeon_exit'):
        self.clear_player(player)
        await super()._leave_instance_locked(player, inst, reason=reason)

    async def _destroy_instance(self, inst, *, notify=False):
        teams = self.world.p11_team
        if (entry := teams.markers.get(inst.team_id)) and entry[0] is inst:
            teams.markers.pop(inst.team_id)
        if (entry := teams.modes.get(inst.team_id)) and entry[1]['spaceno'] == inst.spaceno:
            teams.modes.pop(inst.team_id)
        for store in (teams.stats.first_hits, self.rescues.attempts):
            for key in list(store):
                if key[0] == inst.space_id:
                    del store[key]
        self.auctions.pop(inst.space_id, None)
        self.roll_locks.pop(inst.space_id, None)
        self.drawn = {key for key in self.drawn if key[0] != inst.space_id}
        await super()._destroy_instance(inst, notify=notify)

    async def player_tick(self, player, now):
        inst = _instance(self.world, player)
        self.rescues.tick(player, inst, now)
        pid = pid_of(player)
        if inst and inst.space_id in self.auctions and self.auction_views.get(pid) != _location(player):
            # Only the original recipients can resume a still-open lot in the same copy.
            lots = [lot for lot in self.auctions[inst.space_id].values()
                    if pid in lot['bid_pids'] and now < lot['end_time'] and not lot['finish_bid']]
            if lots:
                self.world.p11_team.notify(player, 'team_start_auction_notify', deepcopy(lots))
            self.auction_views[pid] = _location(player)
        if pause := self.pauses.get(pid):
            if inst is not pause[0] or not _alive(player) or pause[1] != _location(player):
                self.pauses.pop(pid)
        if ticket := self.callbacks.get(pid):
            if ticket[0] is not inst or ticket[1] != _location(player):
                self.callbacks.pop(pid)
        for key in list(self.rings):
            if key[0] not in self.pending_votes:
                self.rings.pop(key)

    async def set_reward_mode(self, session, mode, scene, pids):
        """imp_instance:304–313 opens selection after the leader chooses MODE_NEWBIE."""
        if (type(mode) is not int or not self.supported(scene) or type(pids) is not list):
            return
        manager, pid = self.world.p11_team, session.entity.wire_id
        player = self.world.teams.active(pid)
        if not player or player.session is not session:
            return
        async with player.lock:
            if self.world.teams.active(pid) is not player:
                return
            team = self._team_of_pid(pid)
            info = self.world.tw.get('fuben_rewards', scene)
            data = dict(spaceno=scene, mode=mode, pids=[])
            if not team or team.leader != pid:
                code = NOT_LEADER
            elif self.instance_for_player(player) or player.combat.in_battle or not _alive(player):
                code = IN_BATTLE
            elif (pids or mode not in (1, 2) or mode == 2 and
                  (not info.get('can_daixin') or not info.get('new_reward_mode')
                   or not _started(info, 'new_reward_time', self.clock()) or self._level_error_for(player, scene)
                   or len(team.slots) != self.world.tw.get('instance_guide', scene)['member_limit'])):
                code = NORMAL_MODE
            else:
                code = 0
                previous = manager._mode(team)
                if previous and previous['spaceno'] == scene and previous['mode'] == mode:
                    data = previous
                else:
                    manager.modes[team.tid] = pid, data
                    self.world.teams.broadcast(team)
            manager.send(pid, _MODE, 'set_mode', code, data)
            await manager.deliver(player)

    def select_members(self, player, scene, pids):
        pid, book, manager = pid_of(player), self.world.teams, self.world.p11_team
        team = self._team_of_pid(pid)
        if not self.supported(scene) or type(pids) is not list:
            return False
        info = self.world.tw.get('fuben_rewards', scene)
        inst = self.instance_for_player(player)
        mode = manager._mode(team) if team else None
        code = 0
        if not team or team.leader != pid:
            code = NOT_LEADER
        elif player.combat.in_battle or not _alive(player) or inst and (
                _instance(self.world, player) is not inst or inst.spaceno != scene or inst.boss_in_combat):
            code = IN_BATTLE
        elif (not info.get('can_daixin') or not mode or mode['mode'] != 2 or mode['spaceno'] != scene
              or not _started(info, 'new_reward_time', self.clock())):
            code = NORMAL_MODE
        elif (not info['daixin_limint_min'] <= len(pids) <= info['daixin_limint_max']
              or not all(type(k) is bytes and k in team.profiles for k in pids) or len(set(pids)) != len(pids)
              or any(not (p := book.active(k)) or self._level_error_for(p, scene)
                     or book.by_member.get(k) is not team or not _alive(p)
                     or inst and _instance(self.world, p) is not inst for k in pids)):
            code = PID_LIMIT
        data = dict(mode=2, spaceno=scene, pids=[] if code else list(pids))
        if code:
            manager.send(pid, _MODE, 'change_pids', code, data)
            return False
        if set(mode['pids']) != set(pids):
            manager.modes[team.tid] = pid, data
            book.broadcast(team)
            if inst:
                for key in pids:
                    if key != pid:
                        manager.notify(book.active(key), _MODE, 'change_pids', 0, data)
        manager.send(pid, _MODE, 'change_pids', 0, data)
        return True

    def assist_num(self, player):
        tw = self.world.tw
        inst = _instance(self.world, player)
        if not inst:
            return False
        rewards = tw.get('fuben_rewards', inst.spaceno)
        conf = tw.get('fuben_zhuzhan_config', 1)
        now = self.clock()
        if (not rewards.get('assist_times') or not _started(conf, 'xianci_starting_time', now)
                or tw.get('scene_info', inst.spaceno)['space_type'] not in conf['space_type']):
            return False
        kind = dungeon.period_kind(tw, inst.spaceno)
        data = {}
        for uid in inst.members:
            peer = self.world.teams.active(uid)
            if peer and _instance(self.world, peer) is inst:
                data[uid] = {boss: self._reward_count(peer, self._counter_key(inst, boss), kind, now)
                             for boss, limit in zip(rewards['boss_no'], rewards['assist_times'], strict=True)
                             if limit != -1}
        self.world.p11_team.send(pid_of(player), _MODE, 'assist_num', 0, data)
        return True

    def ring(self, player, target):
        pid, now = pid_of(player), self.monotonic()
        team = self._team_of_pid(pid)
        if (not team or team.leader != pid or type(target) is not bytes or target == pid
                or self._team_of_pid(target) is not team or not (peer := self.world.teams.active(target))):
            return False
        first = self.world.tw.get('fuben_confirm_data', 1)['tixing_anniu_chuxian_shijian']
        for vote in self.pending_votes.values():
            key = vote.vote_id, target
            if (vote.leader_pid == pid and vote.team_id == team.tid and not vote.deciding
                    and any(p is peer for p in vote.members) and target not in vote.votes
                    and vote.started_at + first <= now < vote.deadline and self.rings.get(key, 0) <= now):
                self.rings[key] = now + 10  # dungeon_large_scale_enter_apply.py:210
                self.world.p11_team.notify(peer, 'rpc_instance_be_notify_by_enter_confirm',
                    guard=lambda: self.pending_votes.get(vote.vote_id) is vote and not vote.deciding
                    and target not in vote.votes and self.monotonic() < vote.deadline and team.leader == pid)
                return True
        return False

    def watch_ui(self, player, callback_id):
        """The server's UI issuer owns this receipt. No UIEVENT=53 row is
        currently locked in a formal map. Do not reinterpret a movie ID as a UI.
        """
        inst = _instance(self.world, player)
        if (not inst or not _alive(player) or type(callback_id) not in (bytes, int)
                or not callback_id or pid_of(player) in self.callbacks):
            return
        receipt = asyncio.Event()
        self.callbacks[pid_of(player)] = inst, _location(player), callback_id, receipt
        return receipt

    def finish_ui(self, player, callback_id):
        ticket = self.callbacks.get(pid_of(player))
        if (not ticket or type(callback_id) is not type(ticket[2]) or callback_id != ticket[2]
                or ticket[0] is not _instance(self.world, player) or ticket[1] != _location(player)
                or not _alive(player)):
            return False
        self.callbacks.pop(pid_of(player))
        ticket[3].set()
        return True

    def _navigation(self, inst, pid):
        from hjyy.entities.avatar_members import imp_bot_leader
        entry = imp_bot_leader._active(self.world).get(pid)
        return entry if entry and entry.get('space_id') == inst.space_id else None

    async def pause(self, player, name):
        from hjyy.entities.avatar_members import imp_bot_leader
        pid, inst = pid_of(player), _instance(self.world, player)
        leader = name.startswith('bot_leader')
        if not inst or not _alive(player) or leader != (self._team_of_pid(pid).leader == pid):
            return False
        nav = self._navigation(inst, pid)
        if leader and nav is None:
            return False
        if name.endswith('enter_in_pause'):
            if pid in self.pauses:
                return False
            # state_pause:23,41–49,56–79. Input can replace the initial
            # five-second timer with the default three-second timer. Only
            # in battle does the client force dungeon_bot_config's value.
            duration = (self.world.tw.get('dungeon_bot_config', 1)['zhandouhuifu_shijian']
                        if player.combat.in_battle else 3)
            self.pauses[pid] = inst, _location(player), leader, self.monotonic() + duration, nav
            if leader:
                nav['state'] = 'pause'
            return True
        pause = self.pauses.get(pid)
        if (not pause or pause[0] is not inst or pause[1] != _location(player) or pause[2] != leader
                or self.monotonic() < pause[3] or pause[4] is not nav):
            return False
        self.pauses.pop(pid)
        if leader:
            await imp_bot_leader.update_locked(self.world, inst, player, nav, restart=True)
        else:
            # fellow_states/statem.py:23–30. Respect a stopped team follow.
            leader_id = self._team_of_pid(pid).leader
            follow = self.world.p11_team.follows.get(pid) == (inst.team_id, leader_id)
            self.world.p11_team.send(pid, 'bot_fellow_enter', 'follow' if follow else 'stop')
        return True

    async def _open_rolls(self, inst, boss_no, items, eligible_pids, *, stuff_rid, timeout=dungeon.ROLL_TIMEOUT):
        if timeout == dungeon.ROLL_TIMEOUT and self._navigation(inst, inst.leader_pid):
            timeout = self.world.tw.get('fuben_bot_roll_config', 1)['roll_time']
        return await super()._open_rolls(inst, boss_no, items, eligible_pids, stuff_rid=stuff_rid, timeout=timeout)

    async def roll_vote(self, session, vote_id, vote_type):
        # A manual selection and a bot timer can race each other. The base
        # method reserves choices before SQLite. Guard the room until that
        # revision is visible, and release only an uncommitted reservation.
        player = self.world.players.get(session.entity.guid)
        if not player or player.session is not session:
            return
        uid = vote_id.encode() if type(vote_id) is str else vote_id
        inst = self.instance_for_player(player)
        if not inst or type(uid) is not bytes:
            return
        async with self.roll_locks.setdefault(inst.space_id, asyncio.Lock()):
            vote = inst.active_rolls.get(uid)
            pid = pid_of(player)
            # The existing dungeon._open_rolls can deliver a manual vote
            # while the client is acknowledging arrival. Teams.active excludes
            # that interval. Match the frozen recipient and exact instance
            # here; the base handler rechecks roster and deadline under lock.
            if (not vote or pid in vote.choices or vote.recipients.get(pid) != session.char.id
                    or not inst.member_online.get(pid) or self.instance_for_player(player) is not inst
                    or not player.space_id or self.world.app.codec.wire(player.space_id) != inst.space_id):
                return
            try:
                await super().roll_vote(session, uid, vote_type)
            except BaseException:
                recorded = owner(player, 'roll_votes').get(uid)
                if recorded is not None and pid not in recorded['votes']:
                    vote.choices.pop(pid, None)
                    vote.vote_data.pop(pid, None)
                raise

    async def _settle_rolls(self, inst, rolls, *, timeout):
        if timeout and inst.space_id in self.roll_locks:
            async with self.roll_locks[inst.space_id]:
                return await super()._settle_rolls(inst, rolls, timeout=True)
        return await super()._settle_rolls(inst, rolls, timeout=timeout)

    async def _auto_roll(self, inst, now):
        # dungeon_rolling_reward:405–415. Only a player running instance AI
        # opts into this timer. The original roll_vote still arbitrates the vote.
        pid = inst.leader_pid
        if (pid in self.pauses or not self._navigation(inst, pid)
                or not _alive(player := self.world.teams.active(pid)) or _instance(self.world, player) is not inst):
            return
        row = self.world.tw.get('fuben_bot_roll_config', 1)
        for vote in list(inst.active_rolls.values()):
            if (vote.settled or pid not in vote.vote_pids or pid in vote.choices
                    or vote.started_at + row['auto_time'] > now):
                continue
            choice = (dungeon.ROLL_NEED, dungeon.ROLL_GREED, dungeon.ROLL_ABSTAIN)[row['auto_select']]
            if choice == dungeon.ROLL_NEED and not dungeon.can_need_item(
                    self.world.tw, vote.stuff_no, owner(player, 'base')['school']):
                choice = dungeon.ROLL_GREED
            await self.roll_vote(player.session, vote.vote_id, choice)

    async def tick(self, now_mono=None, now_wall=None):
        await super().tick(now_mono, now_wall)
        now = now_wall if now_wall is not None else self.clock()
        for inst in list(self.instances.values()):
            if inst.active_rolls:
                await self._auto_roll(inst, now)

    async def _pay_boss(self, inst, actor, number):
        await super()._pay_boss(inst, actor, number)
        # Only the existing, server-owned settlement decides eligibility.
        # Never reroll a previously drawn encounter on a delivery retry.
        self._open_lots(inst, number, actor)

    def _open_lots(self, inst, number, actor):
        key = inst.space_id, number
        if (key in self.drawn or number not in inst.payouts or self.instances.get(inst.space_id) is not inst
                or inst.destroyed or number not in inst.boss_numbers or number not in inst.settling
                or inst.boss_actors.get(number) is not actor or actor.body.died is None
                or actor.body.attrs['HP'] > 0):
            return
        tw, now = self.world.tw, int(self.clock())
        rewards = tw.get('fuben_rewards', inst.spaceno)
        entries = rewards.get('boss_jingpai_item')
        window = rewards.get('boss_jingpai_replace_time')
        if window and (datetime(*window[0], tzinfo=day_play.TZ).timestamp() <= now
                       <= datetime(*window[1], tzinfo=day_play.TZ).timestamp()):
            entries = rewards.get('boss_jingpai_item_replaced')
        if not entries:
            return  # A rate_mode ID alone is not a probability.
        self.drawn.add(key)
        personal, _, _ = inst.payouts[number]
        personal = [pid for pid in personal if (pid, f'drop_{number}') not in inst.pending_personal]
        if not personal:
            return
        lots = []
        for serial, probability in entries[inst.boss_numbers.index(number)]:
            row = tw.rows['guild_auction'].get(serial)
            if not row or self.rng.random() >= probability:
                continue
            uid = self.world.app.codec.wire(new_id())
            lot = dict(id=uid, serial_id=serial, start_time=now, end_time=now + row['time'],
                       give_up_info={}, bid_pids=dict.fromkeys(personal, True),
                       max_info={'max_price': row['starting_price'][1]}, finish_bid=False)
            self.auctions.setdefault(inst.space_id, {})[uid] = lot
            lots.append(lot)
        if lots:
            for pid in personal:
                if (peer := self.world.teams.active(pid)) and _instance(self.world, peer) is inst:
                    self.world.p11_team.notify(peer, 'team_start_auction_notify', deepcopy(lots))
                    self.auction_views[pid] = _location(peer)

    def give_up(self, player, uid):
        pid, now, manager = pid_of(player), int(self.clock()), self.world.p11_team
        inst = _instance(self.world, player)
        lot = self.auctions.get(inst.space_id, {}).get(uid) if inst and type(uid) is bytes else None
        if not lot or pid not in lot['bid_pids']:
            manager.send(pid, 'auction_rpc_event', auction.AUCTION_NOT_EXIST,
                         dict(event=11, data={'auctions': []}))
            return False
        if pid not in lot['give_up_info']:
            if (not lot['start_time'] <= now < lot['end_time'] or lot['finish_bid']
                    or lot['max_info'].get('max_pid') == pid):
                manager.send(pid, 'auction_rpc_event', auction.AUCTION_HAS_FINISH,
                             dict(event=11, data={'auctions': []}))
                return False
            lot['give_up_info'][pid] = now
            lot['finish_bid'] = lot['give_up_info'].keys() == lot['bid_pids'].keys()
            for key in lot['bid_pids'].keys() - {pid}:
                if (peer := self.world.teams.active(key)) and _instance(self.world, peer) is inst:
                    manager.notify(peer, 'auction_rpc_event', 0, dict(event=13, data=deepcopy(lot)))
        manager.notify(player, 'auction_rpc_event', 0, dict(event=11, data={'auctions': [deepcopy(lot)]}))
        return True


def _participants(world, player, name, args):
    owners = {player.actor.guid: player}
    if name == 'instance_rescue_success':
        item = world.dungeons.rescues.pending.get(pid_of(player))
        if item and item.rescuer:
            owners.update({p.actor.guid: p for p in (item.caller, item.rescuer)})
    elif name in ('mf_hit', 'mf_hit_none'):
        data = args if name == 'mf_hit_none' else args[-1] if args else None
        if isinstance(data, (list, tuple)) and data and type(data[0]) is bytes:
            link = world.p11_team.fields.by_owner.get(pid_of(player), {}).get(data[0])
            if link and link.zone.index < len(link.zone.timers):
                for peer in battle_fields.pulse_participants(world, player, link.zone):
                    owners[peer.actor.guid] = peer
    elif name == 'mf_trigger_hit_by_skill':
        # The heal target is selected under these locks, never by a client ID.
        if team := world.teams.by_member.get(pid_of(player)):
            for uid in team.profiles:
                if (peer := world.teams.active(uid)) and peer.actor.guid in player.view.members:
                    owners[peer.actor.guid] = peer
    elif name == 'combat_avatar_hit':
        data, = args
        if type(data) is list and len(data) == 7 and _targets(data[5]):
            from hjyy.entities.avatar_members.imp_combat import hit_participants
            return hit_participants(world, player, data[5])
    return tuple(owners.values())


async def _request_locked(world, player, name, args):
    teams, rooms = world.p11_team, world.dungeons
    now = teams.clock()
    if name == 'aggro_get_exact_boss_first_hit_info':
        return await teams.stats.first(player, args[0])
    if name.startswith('combat_'):
        return await _collision(teams, player, name, args[0], now)
    if name.startswith('mf_'):
        return await teams.fields.report(player, name, args, now)
    if name.startswith('instance_rescue_'):
        if name == 'instance_rescue_success':
            return await rooms.rescues.complete(player, *args, now)
        return rooms.rescues.confirm(player, name, args[0], now)
    if name == 'auction_fuben_give_up':
        return rooms.give_up(player, args[0])
    if name.startswith('bot_'):
        return await rooms.pause(player, name)
    if name == 'instance_team_get_teammate_boss_reward_assist_num':
        return rooms.assist_num(player)
    if name == 'rpc_instance_finish_ui':
        return rooms.finish_ui(player, args[0])
    if name == 'rpc_instance_notify_enter_confirm':
        return rooms.ring(player, args[0])
    if name == 'rpc_instance_set_team_daixin_pids':
        return rooms.select_members(player, *args)
    if name == 'rpc_team_set_invite_friend_only':
        return await teams.setting(player, args[0])
    if name.startswith('team_notify_position_'):
        return teams.mark(player, name, args)
    if name in ('team_attend_to', 'team_request_attend', 'team_reply_attend'):
        return teams.travel(player, name, args)
    return False


async def request(session, name, args):
    world = session.app.world
    player = world.teams.active(session.entity.wire_id)
    if not player or player.session is not session:
        return False
    started = perf_counter()
    hot = name.startswith(('combat_', 'mf_'))
    with combat.observe(session, name, started) if hot else nullcontext():
        owners = _participants(world, player, name, args)
        async with combat.participants(owners) as locked:
            if (any(world.teams.active(pid_of(p)) is not p for p in owners)
                    or any(locked.get(p.actor.guid) is not p for p in _participants(world, player, name, args))):
                return False
            accepted = await _request_locked(world, player, name, args)
            if not accepted and not name.startswith('mf_'):
                session.log('protocol', event='p12_combat_dungeon_rejected', rpc_name=name)
        # Delivery may need to wait for the owner again, never for a peer.
        async with combat.participants((player,)):
            if world.teams.active(pid_of(player)) is player:
                with combat.measure_phase('push_ms'):
                    await world.p11_team.deliver(player)
    return bool(accepted)
