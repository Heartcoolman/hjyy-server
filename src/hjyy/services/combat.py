"""TW 63.1.1.79 default panel and session-local casts. No client-authorized damage."""
from dataclasses import dataclass, field
import math
import time

from generated import common_pb2 as pb
from hjyy.protocol.area_props import assignments
from hjyy.protocol.methods import GATE_CLIENT
from .tables import TableError, positive


# skill[130_1,115_1].des_show explicitly describes these timed effects on the
# caster. Don't treat with_buff (hit effects), toggles or ambiguous tiers as such.
_TIMED = {130: (1040, 540194), 115: (1027,)}
_TS_BASE = 1561910400  # common/consts/buff_consts.TS_BASE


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


def _visible_target(world, player, target_id, row):
    if type(target_id) is not bytes:
        return False
    if not target_id:
        return row.get('target_type') == 0
    origin = player.actor.body
    candidates = world.candidates(origin.spaceno, simulator=player.session.is_simulator)
    for guid, member in player.view.members.items():
        actor = member.actor
        if (actor.entity.kind != 'Monster' or actor.entity.wire_id != target_id
                or candidates.get(guid) is not actor):
            continue
        # target.py:479 -> common/formula.py:413. Only support a target whose
        # center is in range; edges requiring a collision radius are unverified.
        x, y, z = actor.body.position
        a, b, c = origin.position
        top, bottom = row['attack_distance_vertical']
        return (bottom < y - b < top
                and math.hypot(x - a, z - c) < row['attack_distance_horizontal'])
    return False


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

    def start_cd(self, value, now):
        # SkillService.report_skill_cd:482 sends skill_id=[main_id] at the
        # end of a combo or on interrupt (SkillStatePre:24, SkillBase:214).
        if (type(value) is not list or len(value) != 1 or not positive(value[0])
                or value[0] != self.pending_cd):
            return 'unmatched_cooldown'
        self.deadlines[value[0]] = now + self.duration
        self.pending_cd = self.combo = None

    def begin(self, world, player, data, now):
        # SkillHelper.report_to_server:139-283 -> AvatarSkillBeginInfo.__slots__
        # (combat_net_info2:8) in InfoBase.serialize:17 order. Never apply the
        # reported position, effect number, timestamps or magic-field targets.
        if type(data) is not list or len(data) != 13:
            return 'invalid_cast'
        target, waiting, no, tid = data[4], data[7], data[8], data[9]
        if (not positive(no) or not positive(tid) or tid <= self.last_tid
                or type(waiting) is not int or waiting not in (0, 1) or data[12] != []):
            return 'invalid_cast'
        tw, school = world.tw, player.actor.body.school
        row = _row(tw, school, no)
        main = row.get('main_skill', no)
        panel = next((item for slot, item in _panel(tw, school)
                      if item['default_skill'] == main), None)
        if not panel or no != main and no != self.combo:
            return 'unavailable_skill'
        first = _row(tw, school, main)
        if player.actor.body.level < max(panel['level'], first.get('learn_level', 0)):
            return 'locked_skill'
        if (row.get('target_type') != 0 or first.get('release_count', 1) > 1
                or first.get('same_cd_skill') or first.get('ignore_gcd')
                or panel['skill_slot'] != 'attack' and not panel['skill_slot'].startswith('skill_')
                or row.get('skill_begin_buff', ()) != _TIMED.get(no, ())):
            return 'unsupported_skill'
        if not _visible_target(world, player, target, row):
            return 'invalid_target'
        # AvatarSkillItem.is_in_cd:377 includes the server's 0.2s tolerance.
        # SkillManager.is_in_common_cd:324 compares different main skills.
        if (now + 0.2 <= self.deadlines.get(main, -math.inf)
                or self.common_id != main and now <= self.common_end
                or self.pending_cd is not None and no != self.combo):
            return 'cooldown'
        additions = {}
        for number in row.get('skill_begin_buff', ()):
            effect = tw.get('buffs', f'{number}_1')
            if (effect['No'] != number or effect['level'] != 1 or effect['rm_cond'] != 1
                    or effect['rm_param'] <= 0):
                raise TableError('buffs', number, reason='unsupported_effect')
            additions[number] = (effect, now, player.actor.body.spaceno)
        # SkillService.report_common_skill_cd:490 excludes the attack slot.
        # SkillManager.set_common_cd:295 uses skill.sys_d, not avatar_skill_base.
        if panel['skill_slot'] != 'attack':
            extra = tw.get('operation_config', 1)['skill_common_cd_time']
            self.common_end = now + row.get('common_cd', 0) + extra
            self.common_id = main
        self.pending_cd, self.duration = main, first['cd']
        self.combo, self.last_tid = row.get('combo'), tid
        self.effects.update(additions)

    async def send_effects(self, player):
        # battle_members/imp_common.py:7 and buff_item2.py:35,74,78:
        # oc_buffs[str(No)] encodes duration and relative start in tenths.
        fields = {str(no): dict(No=no, level=row['level'], duration=round(row['rm_param'] * 10),
                                start_ts=int((start - _TS_BASE) * 10))
                  for no, (row, start, _) in self.effects.items()}
        packet = pb.AoiProp(guid=player.actor.guid, props=assignments(
            {'buffs_data': {'oc_buffs': fields}}))
        await player.session.conn.send(GATE_CLIENT['update_aoi_props'], packet.SerializeToString())

    async def tick(self, player):
        if not self.effects:
            return
        now = time.time()
        expired = [no for no, (row, start, scene) in self.effects.items()
                   if now > start + row['rm_param']
                   or row.get('change_space_delete') and player.actor.body.spaceno != scene]
        if expired:
            for no in expired:
                del self.effects[no]
            await self.send_effects(player)
