"""TW 63.1.1.79 skill state. The client reports animation cues, never outcomes."""
from dataclasses import dataclass, field
import math
import time
from uuid import uuid4

from hjyy.sync.schema import View
from . import battle_effects as buffs
from .battle_math import player_attrs, within
from .monsters import refresh
from .tables import TableError, positive
from .tw_contracts import sync_event


def _row(tw, school, no):
    # common_prop/skills.py:26,400 creates default SkillItem(_level=1).
    sid = f'{no}_1'
    row = tw.get('skill', sid)
    base = tw.get('avatar_skill_base', no)
    if (row.get('sid') != sid or row.get('id') != no or row.get('school') != school
            or base.get('id') != no or base.get('school') != school
            or row.get('level', 1) != 1 or row.get('cd') != base.get('cd')
            or type(row.get('cd')) not in (int, float) or row['cd'] < 0):
        raise TableError('skill', sid, reason='unsupported_default')
    return row


def _panel(tw, school):
    return sorted((slot, row) for (sid, slot), row in tw.rows['skill_panel'].items()
                  if sid == school and row['id'] == (school, slot) and row['school_id'] == sid)


def visible(world, player, eid):
    """Both the current world and this exact AOI subscription must agree."""
    if type(eid) is not bytes or not eid:
        return
    if eid == player.actor.entity.wire_id:
        return player.actor
    scene = player.actor.body.spaceno
    current = world.candidates(scene, simulator=player.session.is_simulator)
    for guid, member in player.view.members.items():
        actor = member.actor
        if actor.entity.wire_id == eid and current.get(guid) is actor:
            if actor.entity.kind == 'Monster' and actor.body.died is None:
                return actor
            if actor.entity.kind == 'Avatar' and not world.players[guid].combat.dead:
                return actor


def _visible_target(world, player, target_id, row):
    if not target_id:
        return type(target_id) is bytes and row.get('target_type') == 0
    actor = visible(world, player, target_id)
    if actor is None:
        return False
    # target.py:479 -> common/formula.py:413. Validate the server positions.
    if row.get('type') == 6:
        if actor.entity.kind != 'Avatar':
            return False
        # common/consts/combat_consts: TARGET_FRIEND=1, TARGET_SELF=4,
        # TARGET_TEAM_FRIEND=3. Local PvE avatars are friendly, not teammates.
        if (4 if actor is player.actor else 1) not in row.get('target_party', ()):
            return False
    elif actor.entity.kind != 'Monster':
        return False
    return within(player.actor.body.position, actor.body.position, row['attack_distance_horizontal'],
                  row['attack_distance_vertical'])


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


async def finish(world, player, receipt=None):
    await world.flush_owner(player)
    if receipt:
        await world.app.db.delivered(receipt)


async def dismount(world, player):
    if player.actor.properties.has_root('mount'):
        from .mounts import dismount_locked
        await dismount_locked(world, player)


@dataclass
class Combat:
    last_tid: int = 0
    pending_cd: int | None = None
    duration: float = 0
    deadlines: dict = field(default_factory=dict)
    common_id: int | None = None
    common_end: float = 0
    combo: int | None = None
    effects: dict = field(default_factory=dict)
    dead: bool = False
    in_battle: bool = False
    target: bytes = b''
    cast: Cast | None = None

    @property
    def forbid_move(self):
        return self.dead or buffs.has(self.effects, 'fb_move')

    def restore_death(self, player):
        self.dead = True
        player.actor.sync(sync_event('Die'), [None, False, []], observers=False)

    @staticmethod
    def skills(tw, base):
        # avatar/skills.py:169,334,346 indexes slot by integer. A locked slot
        # still shows its default icon. School 10's non-contiguous tail isn't
        # representable without guessing placeholders; omit that tail.
        school = base['school']
        slots = []
        result = {'slot': slots}
        for slot, panel in _panel(tw, school):
            if slot != len(slots):
                break
            no = panel['default_skill']
            slots.append(no)
            while no and no not in result:
                try:
                    row = _row(tw, school, no)
                except TableError:
                    break
                result[no] = dict(skill_id=no, _level=1, cd=row['cd'])
                no = row.get('combo')
        return result

    async def commit(self, world, player, *, effects=None, battle=None, target=None,
                     edit=None, operation=None):
        """Project session changes in the same revision as a debit, heal or kill."""
        effects = self.effects if effects is None else effects
        battle = self.in_battle if battle is None else battle
        target = self.target if target is None else target
        status = battle != self.in_battle or target != self.target
        if effects == self.effects and not status and not edit:
            return

        def change(state):
            if effects != self.effects:
                state['buffs_data'] = buffs.fields(effects)
            if status:
                state['combat'] = {'in_battle': battle, 'target_id': target}
            if edit:
                edit(state)
            return b'combat'

        receipt = await world.change_locked(player, operation or uuid4().hex, change)
        self.effects, self.in_battle, self.target = effects, battle, target
        return receipt

    def start_cd(self, value, now):
        # SkillService.report_skill_cd:482 sends skill_id=[main_id] at the
        # end of a combo or on interrupt (SkillStatePre:24, SkillBase:214).
        if (type(value) is not list or len(value) != 1 or not positive(value[0])
                or value[0] != self.pending_cd):
            return 'unmatched_cooldown'
        self.deadlines[value[0]] = now + self.duration
        self.pending_cd = self.combo = None

    def end(self, player, data, now):
        cast = self.cast
        if (not cast or type(data) is not list or len(data) != 3
                or any(type(x) is not int for x in data)
                or data[0] not in (cast.main, cast.row['id']) or data[2] != cast.tid + 1
                or cast.epoch != player.view.epoch):
            return 'unmatched_skill_end'
        if data[1] or not self.combo:
            self.stop(player, now)
        else:
            self.cast = None
            player.actor.sync(sync_event('SkillEnd'), {})

    def stop(self, player, now):
        if self.cast:
            if self.cast.epoch == player.view.epoch:
                player.actor.sync(sync_event('SkillEnd'), {})
            self.cast = None
        if self.pending_cd:
            self.start_cd([self.pending_cd], now)

    async def begin(self, world, player, data, now):
        # skill_helper.py:139-283, AvatarSkillBeginInfo.__slots__. Reported
        # transforms, effect numbers and timestamps never authorize state changes.
        if type(data) is not list or len(data) != 13:
            return 'invalid_cast'
        target, waiting, no, tid = data[4], data[7], data[8], data[9]
        if (not positive(no) or not positive(tid) or tid <= self.last_tid
                or type(waiting) is not int or waiting not in (0, 1) or data[12] != []
                or type(target) is not bytes):
            return 'invalid_cast'
        if self.dead or buffs.has(self.effects, 'fb_skill'):
            return 'disabled_cast'
        tw, actor = world.tw, player.actor
        school = actor.body.school
        row = _row(tw, school, no)
        main = row.get('main_skill', no)
        first = _row(tw, school, main)
        roll = row.get('mode') == 'roll'
        if roll:
            jump = tw.get('jump_cost', f'{school}_roll_1')
            if jump['id'] != no or jump['mode'] != row['mode'] or buffs.has(self.effects, 'fb_roll'):
                return 'invalid_roll'
            target, growth, cost = b'', None, 0  # rpc_server_jump_cost_by_roll owns QP.
        else:
            panel = next((item for slot, item in _panel(tw, school)
                          if item['default_skill'] == main), None)
            if not panel or no != main and no != self.combo:
                return 'unavailable_skill'
            if actor.body.level < max(panel['level'], first.get('learn_level', 0)):
                return 'locked_skill'
            if (first.get('release_count', 1) > 1 or first.get('same_cd_skill')
                    or first.get('ignore_gcd') or row.get('target_type') != 0
                    or panel['skill_slot'] != 'attack' and not panel['skill_slot'].startswith('skill_')):
                return 'unsupported_skill'
            if not _visible_target(world, player, target, row):
                return 'invalid_target'
            if (now + 0.2 <= self.deadlines.get(main, -math.inf)
                    or self.common_id != main and now <= self.common_end
                    or self.pending_cd is not None and no != self.combo):
                return 'cooldown'
            skills = (actor.properties.snapshot_root('skills', View.OWNER)
                      if actor.properties.has_root('skills') else self.skills(tw, {'school': school}))
            learned = skills.get(main, {}).get('_level')
            if not positive(learned):
                return 'unlearned_skill'
            growth = tw.get('skill_dmg', f'{main}_{learned}')
            cost = int(growth['MP'] * max(0, 1 + buffs.modifier(self.effects, 'vam_mp_reduce')))
            if no != main:
                cost = 0
            attrs = player_attrs(tw, actor)
            if cost > attrs.get('MP', attrs['MP_MAX']):
                return 'insufficient_mp'
        additions = buffs.active(self.effects, now, actor.body.spaceno, battle=self.in_battle, casting=True)
        for number in row.get('skill_begin_buff', ()):
            buffs.apply(additions, tw, number, now, actor.body.spaceno, battle=self.in_battle)

        def debit(state):
            attr = state['attr']
            cap = attr.setdefault('MP_MAX', attrs['MP_MAX'])
            attr['MP'] = attr.get('MP', cap) - cost

        await dismount(world, player)
        receipt = await self.commit(world, player, effects=additions, edit=debit if cost else None)
        if roll:
            self.stop(player, now)
            self.common_end, self.common_id = 0, None
        elif panel['skill_slot'] != 'attack':
            self.common_end = now + row.get('common_cd', 0) + tw.get('operation_config', 1)['skill_common_cd_time']
            self.common_id = main
        self.pending_cd, self.duration = main, first['cd']
        self.combo, self.last_tid = row.get('combo'), tid
        # Allow the configured cue buffer after the skill's common/combination window.
        window = max(row.get('common_cd', 0), row.get('comb_duration', 0))
        self.cast = Cast(row, growth, main, tid, player.view.epoch, target,
                         now + window + tw.get('operation_config', 1)['skill_save_time'])
        actor.sync(sync_event('Skill'), [actor.body.yaw, list(actor.body.position), b'', 0, target,
                                         b'', 0, waiting, no, tid, [], b'', []])
        if waiting:
            await player.session.reply('rpc_combat_skill_begin_succ', dict(skill_tid=tid))
        await finish(world, player, receipt)

    async def tick(self, player):
        from .battle_hits import monster_strike
        world, now = player.session.app.world, time.time()
        actor, scene = player.actor, player.actor.body.spaceno
        if self.cast and (self.cast.epoch != player.view.epoch or now >= self.cast.expiry):
            self.stop(player, now)
        refresh(world, now)
        battle = False
        for (spaceno, _), mob in list(world.monsters.items()):
            body = mob.body
            if spaceno != scene or not (body.hate or body.returning or body.effects):
                continue
            if body.advance(world, player, mob, now):
                await monster_strike(world, player, mob, now)
            battle |= actor.guid in body.hate and not self.dead
        target = self.target if visible(world, player, self.target) else b''
        effects = buffs.active(self.effects, now, scene, battle=battle)
        receipt = await self.commit(world, player, battle=battle, target=target, effects=effects)
        if receipt:
            await finish(world, player, receipt)
