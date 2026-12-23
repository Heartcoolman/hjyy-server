"""TW 63.1.1.79 skill state. The client reports animation cues, never outcomes."""
from dataclasses import dataclass, field
import math
import time
from uuid import uuid4

from hjyy.sync.schema import View
from . import battle_effects as buffs, skill_panel
from .battle_math import elements, player_attrs
from .battle_range import facing, in_reach
from .monsters import refresh
from .movement import movement_delivery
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


def mana_cost(growth, skill, attrs, effects):
    # avatar/skill_item.py:63 COST_MP applies the owner's reductions then ceil.
    # common_prop/buff_own.py initializes vam_mp_reduce to a factor of 1.
    cost = (growth.get('MP') or 0) * (1 - skill.get('mp_reduce_rate', 0))
    cost *= 1 + attrs.get('RATE_UP_MP', 0)
    cost *= 1 + buffs.modifier(effects, 'vam_mp_reduce')
    return max(0, math.ceil(cost))


def visible(world, player, eid):
    """Both the current world and this exact AOI subscription must agree."""
    if type(eid) is not bytes or not eid:
        return
    if eid == player.actor.entity.wire_id:
        return player.actor
    scene = player.actor.body.spaceno
    dungeons = getattr(world, 'dungeons', None)
    inst = dungeons.instance_for_player(player) if dungeons is not None else None
    if inst is not None:
        # Strictly scoped to this team's private monster pool and instance members.
        current = dungeons.candidates_for(player) or {}
    else:
        current = world.candidates(scene, simulator=player.session.is_simulator)
        # A cue can arrive between the task's lifetime limit and the next tick.
        now = time.time()
        current.update({mob.guid: mob for mob in player.view.private_monsters.values()
                        if mob.body.point.scene == scene and mob.body.expires is not None
                        and now < mob.body.expires})
    for guid, member in player.view.members.items():
        actor = member.actor
        if actor.entity.wire_id == eid and current.get(guid) is actor:
            if actor.entity.kind == 'Monster' and actor.body.died is None:
                return actor
            if actor.entity.kind == 'Avatar' and not world.players[guid].combat.dead:
                return actor


def _public_target(player, eid):
    if eid and any(mob.entity.wire_id == eid for mob in player.view.private_monsters.values()):
        return b''
    return eid


def valid_party(player, actor, row):
    if row.get('type') == 6:
        if actor.entity.kind != 'Avatar':
            return False
        # common/consts/combat_consts: TARGET_FRIEND=1, TARGET_SELF=4,
        # TARGET_TEAM_FRIEND=3. Local PvE avatars are friendly, not teammates.
        return (4 if actor is player.actor else 1) in row.get('target_party', ())
    return actor.entity.kind == 'Monster'


def _cast_error(tw, player, actor, row):
    if actor is None:
        return 'cast_target_not_visible'
    if not valid_party(player, actor, row):
        return 'cast_target_party'
    if not in_reach(tw, player.actor, actor, row):
        return 'cast_out_of_reach'


def _visible_target(world, player, target_id, row):
    if not target_id:
        return type(target_id) is bytes and row.get('target_type') == 0
    return _cast_error(world.tw, player, visible(world, player, target_id), row) is None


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


async def finish(world, player, receipt=None):
    async with movement_delivery(player.session):
        await world.flush_owner(player)
    if receipt:
        await world.app.db.delivered(receipt)


async def dismount(world, player):
    if player.actor.properties.has_root('mount'):
        from .mounts import dismount_locked
        await dismount_locked(world, player)


def avatar_death(hit=None):
    # state_die.enter and player_other/sync_die.die both deserialize
    # FushenDeadInfo before continuing. InfoBase indexes all three slots
    # even when baby_id is empty (no possession).
    # HitServer.parse_and_get_anim takes len(hit) even on a reconnect.
    return [[] if hit is None else hit, False, [b'', b'', b'']]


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
    combo_until: float = 0
    fields: list = field(default_factory=list)
    effects: dict = field(default_factory=dict)
    dead: bool = False
    in_battle: bool = False
    manual_epoch: int | None = None
    target: bytes = b''
    cast: Cast | None = None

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

    def enter_scene(self, tw, scene):
        self.effects = buffs.enter_scene(self.effects, tw, scene, time.time(), dead=self.dead)

    @staticmethod
    def skills(tw, base):
        # avatar/skills.py:169,334,346 indexes slot by integer. A locked slot
        # still shows its default icon. School 10's non-contiguous tail isn't
        # representable without guessing placeholders; omit that tail.
        school = base['school']
        slots = []
        result = {'slot': slots}
        for slot, panel in skill_panel.rows(tw, school):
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

    async def commit(self, world, player, *, effects=None, battle=None, target=None, manual=None,
                     edit=None, operation=None):
        """Project session changes in the same revision as a debit, heal or kill."""
        effects = self.effects if effects is None else effects
        battle = self.in_battle if battle is None else battle
        target = self.target if target is None else target
        # combat_service.py:507 clears the local button mode on world load.
        if manual is None:
            manual = self.manual_epoch == player.view.epoch
        epoch = player.view.epoch if manual else None
        status = battle != self.in_battle or target != self.target
        if effects == self.effects and not status and self.manual_epoch == epoch and not edit:
            return

        public_target = _public_target(player, target)

        def change(state):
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
            return b'combat'

        receipt = await world.change_locked(player, operation or uuid4().hex, change)
        for no in self.effects.keys() | effects.keys():
            previous, current = self.effects.get(no), effects.get(no)
            if ((current or previous).row.get('buff_level_coefficient')
                    and (not previous or not current or previous.stacks != current.stacks)):
                player.session.log('protocol', event='buff_stack', buff=no,
                                   stacks=current.stacks if current else 0)
        self.effects, self.in_battle, self.target = effects, battle, target
        self.manual_epoch = epoch
        return receipt

    def start_cd(self, value, now):
        # SkillService.report_skill_cd:482 sends skill_id=[main_id] at the
        # end of a combo or on interrupt (SkillStatePre:24, SkillBase:214).
        if type(value) is not list or len(value) != 1 or not positive(value[0]):
            return 'unmatched_cooldown'
        if not self.pending_cd and self.reported_cd == (value[0], self.last_tid):
            return  # The server already closed the same cast. Never extend the deadline.
        if value[0] != self.pending_cd:
            return 'unmatched_cooldown'
        self.deadlines[value[0]] = now + self.duration
        self.reported_cd = value[0], self.last_tid
        self.pending_cd = self.combo = None
        self.combo_until = 0

    def end(self, player, data, now):
        cast = self.cast
        if (type(data) is not list or len(data) != 3
                or any(type(x) is not int or x < 0 for x in data)):
            return 'unmatched_skill_end'
        if not cast and self.last_ended:
            epoch, main, combo, tid = self.last_ended
            if epoch == player.view.epoch and data[0] in (main, combo) and data[2] == tid + 1:
                return  # Expiry or server-side control already sent SkillEnd.
        if (not cast or data[0] not in (cast.main, cast.row['id']) or data[2] != cast.tid + 1
                or cast.epoch != player.view.epoch):
            return 'unmatched_skill_end'
        # SkillBase.clear:236 only reports cooldown when leaving the main skill.
        if not self.combo or data[1] not in (0, cast.main, self.combo):
            self.stop(player, now)
        else:
            self.combo_until = cast.expiry
            self._finish_cast(player)

    def _finish_cast(self, player):
        cast = self.cast
        self.last_ended = cast.epoch, cast.main, cast.row['id'], cast.tid
        if cast.epoch == player.view.epoch:
            player.actor.sync(sync_event('SkillEnd'), {})
        self.cast = None

    def stop(self, player, now):
        if self.cast:
            self._finish_cast(player)
        if self.pending_cd:
            self.start_cd([self.pending_cd], now)

    def _expire_cast(self, player, now):
        if (self.cast and (self.cast.epoch != player.view.epoch or now >= self.cast.expiry)
                or self.combo_until and (now >= self.combo_until
                                        or self.last_ended[0] != player.view.epoch)):
            self.stop(player, now)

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
        # A packet may arrive just before the next service tick.
        self._expire_cast(player, now)
        tw, actor = world.tw, player.actor
        school = actor.body.school
        row = _row(tw, school, no)
        main = row.get('main_skill', no)
        first = _row(tw, school, main)
        roll = row.get('mode') == 'roll'
        locked = None
        if roll:
            jump = tw.get('jump_cost', f'{school}_roll_1')
            if jump['id'] != no or jump['mode'] != row['mode'] or buffs.has(self.effects, 'fb_roll'):
                return 'invalid_roll'
            target, growth, cost = b'', None, 0  # rpc_server_jump_cost_by_roll owns QP.
        else:
            panel = skill_panel.native(tw, school, main)
            replacements = {}
            for effect in self.effects.values():
                pairs = effect.row.get('skill_replace', ())
                replacements.update(zip(pairs[::2], pairs[1::2]))
            if not panel or no not in (main, replacements.get(main), self.combo):
                return 'unavailable_skill'
            if actor.body.level < max(panel['level'], first.get('learn_level', 0)):
                return 'locked_skill'
            if (first.get('release_count', 1) > 1 or first.get('same_cd_skill')
                    or first.get('ignore_gcd') or row.get('target_type') != 0
                    or panel['skill_slot'] != 'attack' and not panel['skill_slot'].startswith('skill_')):
                return 'unsupported_skill'
            if target:
                locked = visible(world, player, target)
                error = _cast_error(tw, player, locked, row)
                if error:
                    return error
            if (now + 0.2 <= self.deadlines.get(main, -math.inf)
                    or self.common_id != main and now <= self.common_end
                    or self.pending_cd is not None and no != self.combo):
                return 'cooldown'
            skills = actor.properties.snapshot_root('skills', View.OWNER)
            learned = skills.get(main, {}).get('_level')
            if not positive(learned) or main not in skills['slot']:
                return 'unlearned_skill'
            if actor.body.level < tw.get('skill_panel', (school, skills['slot'].index(main)))['level']:
                return 'locked_skill'
            growth = tw.get('skill_dmg', f'{main}_{learned}')
            attrs = player_attrs(actor)
            cost = mana_cost(growth, skills[main], attrs, self.effects) if no != self.combo else 0
            if cost > attrs['MP']:
                return 'insufficient_mp'
            if row.get('type') != 6 and elements(tw, attrs, growth) is None:
                player.session.log('protocol', event='damage_component_unavailable',
                                   skill=no, component='PRO_DMG', table='school_c_pro_atk')
        additions = buffs.active(self.effects, now, actor.body.spaceno, battle=self.in_battle, casting=True)
        for number in row.get('skill_begin_buff', ()):
            buffs.apply(additions, tw, number, now, actor.body.spaceno, battle=self.in_battle)

        def debit(state):
            state['attr']['MP'] -= cost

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
        self.combo_until = 0
        # Allow the configured cue buffer after the skill's common/combination window.
        window = max(row.get('common_cd', 0), row.get('comb_duration', 0))
        self.cast = Cast(row, growth, main, tid, player.view.epoch, target,
                         now + window + tw.get('operation_config', 1)['skill_save_time'],
                         yaw=facing(actor, locked, row))
        actor.sync(sync_event('Skill'), [self.cast.yaw, list(actor.body.position), b'', 0,
                                         _public_target(player, target), b'', 0, waiting,
                                         no, tid, [], b'', []])
        if waiting:
            await player.session.reply('rpc_combat_skill_begin_succ', dict(skill_tid=tid))
        await finish(world, player, receipt)

    async def tick(self, player):
        from . import battle_fields, battle_rewards, story_monsters
        from .battle_hits import monster_strike
        world, now = player.session.app.world, time.time()
        actor, scene = player.actor, player.actor.body.spaceno
        if scene == battle_rewards.SCENE:
            await battle_rewards.arrive(world, player)
            now = time.time()
        self._expire_cast(player, now)
        refresh(world, now)
        story_monsters.tick(world, player, now)
        if self.fields:
            await battle_fields.tick(world, player, now)
        battle = False
        dungeons = getattr(world, 'dungeons', None)
        inst = dungeons.instance_for_player(player) if dungeons is not None else None
        pool = (dungeons.private_monster_pool(inst) if inst is not None
                else (*world.monsters.values(), *player.view.private_monsters.values()))
        for mob in pool:
            body = mob.body
            if body.point.scene != scene or not (body.hate or body.returning or body.effects):
                continue
            if body.advance(world, player, mob, now):
                await monster_strike(world, player, mob, now)
            battle |= actor.guid in body.hate and not self.dead
        target = self.target if visible(world, player, self.target) else b''
        effects = buffs.active(self.effects, now, scene, battle=battle)
        receipt = await self.commit(world, player, battle=battle, target=target, effects=effects)
        if receipt:
            await finish(world, player, receipt)
