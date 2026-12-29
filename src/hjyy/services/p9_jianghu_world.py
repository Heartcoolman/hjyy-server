"""TW 63.1.1.79 table-driven common world events, server-only draft.

world_common_trigger_class:96/118/167/191/217/246 supplies wire entity,
radius, scene and region IDs. imp_world_common:14/23, world_common_const
and world_common_service:371/387/445/465/475/512 specify result envelopes,
NPC bubble str[], dialog npc_dialog[], graph/clip anim[] and durations.
avatar/world_function_attr:17/24/57 defines bounded, decaying values.
world_common_trigger_class:87/160/207/236 uses the derived client index
world_common_new_trigger_info. property_define/npc/__init__.py:26
defaults serial_id to 0 for actors lacking an authored static placement.
imp_area_tip:10/14 passes region_id to world_area_manager:95/115 unchanged.
area_service:76 iterates the region table keys. All 27 trigger rows with
direct actor creation place their actor inside the polygon of that ID.
region_tag is a separate index. Trigger 627 has no matching region ID in
scene 47 and process 1198 probability=0. Never substitute region 29.
TriggerPlayerExpression:42/49 checks player_expression and sends one int.
WorldCommonService:535/671/681 reads [graph, clip], dialogs_no and black_text.
Processes 54..61 use status 37 (s7 region 1) and the expression critic at
spaces.s7.npc[300339]. world_function achievements have type 25 and unit 1.
Scene 7 process 218 issues npc_emails[3835] independently of favor thresholds.
NpcTalk:385–464,1147 and npc_func.transport_and_navigate:458 bind visible
button slots to goto_btn_config. WorldCommonService.trigger_btn_event:398–435
confirms token_deduct and sends process_no and btn_cd, including after
chat_with_npc_end (phone P22291–22298). text_msg[148461], money_consts and
wealth_token_definition[3] agree on copper. NPC world_function_attr:14,26
and NpcTalk:394–397 read the hidden slot list on the NPC, never the avatar.

SERVER_DRAFT_POLICY: use Taipei game-day boundaries, [low, high) sections,
seconds for cooldowns, per-character NPC state, first eligible process by
ID and one real transition per region edge. Unsupported conditions never
match, unsupported effects cancel the whole draft. No implicit success or
automatic task completion. The archive is not a runtime data source.
Require an active permitted expression, an actual nearby critic and no
duplicate reward. Use game days for simple reward_group_limit.limit only.
"""
from datetime import datetime
import math
from dataclasses import dataclass, replace
import re
import time

from hjyy.protocol.entity_id import new_id
from hjyy.sync.engine import Properties
from hjyy.sync.live import LIVE_VERSION, NPC
from hjyy.sync.p9_jianghu import JOURNAL, WORLD
from hjyy.sync.schema import Flag, Rule, View
from . import day_play, draft_rewards, mail, money_exchange, p8_achieve_book, story_engine
from .p9_jianghu import Observed, Rejected, TriggerFailure, require
from .movement import movement_delivery
from .chapter_rules import NPC_RADIUS
from .tables import positive, position
from .task_items import NORMAL_BAG, item_entries
from .visibility import Actor, Stationary

TABLES = tuple('world_common_' + k for k in (
    'trigger_info', 'status_info', 'process_info', 'function_info', 'player', 'npc', 'basic_info'))
TRIGGERS, STATUS, PROCESSES, EFFECTS, PLAYERS, NPCS, BASIC = TABLES
CLIENT = 'world_common_new_trigger_info'
_BUTTON_CALL = re.compile(
    r'G\.service\.world_common\.trigger_btn_event\(([0-9]+)(?:,([0-9]+),[0-9]+)?\)')
_ALL = Flag.ALL_CLIENTS
_PRIVATE_NPC = replace(NPC, children={**NPC.children, WORLD: Rule(dict, _ALL, children={
    'attr': Rule(dict, _ALL, children={
        'npc_button_hide': Rule(list, _ALL, item=Rule(int, _ALL)),
    }),
})})
_CONDITIONS = frozenset("""
id player_attribute player_attribute_section npc_no npc_attribute npc_attribute_section
player_school date scene_range item_have weather player_buff
""".split())
_FUNCTIONS = frozenset("""
id npc_no npc_popo npc_popo_duration npc_dialog npc_dialog_duration npc_anmi
npc_attribute npc_attribute_change player_attribute player_attribute_change
player_popo player_popo_duration goto_id cutscene range_max fetch_task_no
npc_local_create npc_coordinate npc_yaw lifetime npc_delete
achievement reward mail_id black_text black_text_duration dialogs_no player_anmi player_buff
""".split())
_BUTTON_FUNCTIONS = _FUNCTIONS.union(('npc_button_hide', 'token_deduct', 'if_pop'))
_PATH = re.compile(r'([a-z_]+)\.([A-Za-z_]+)(?:\[([0-9]+)\])?')
_NAMES = {'enter_space': 'scene_in', 'enter_range': 'npc_range', 'play_expression': 'player_expression',
          'chat_with_npc': 'npc_chat', 'enter_region_in_space': 'scene_range_in',
          'leave_region_in_space': 'scene_range_out'}


def _index(tw):
    def build():
        require(tw, (*TABLES, CLIENT))
        grouped = {}
        for i, row in sorted(tw.rows[PROCESSES].items()):
            if row.get('trigger'):
                grouped.setdefault(row['trigger'], []).append(i)
        triggers = {}
        for row in sorted(tw.rows[TRIGGERS].values(), key=lambda x: x['id']):
            for kind in (*_NAMES.values(), 'npc_gift', 'task_finish'):
                if kind in row:
                    triggers.setdefault(kind, []).append(row)
        attrs = {key: {r['name']: r for r in tw.rows[key].values() if r.get('name')}
                 for key in (PLAYERS, NPCS)}
        return grouped, triggers, attrs
    return story_engine._cached(tw, 'p9_world_common', 0, build)


def _inside(tw, seen, area):
    row = tw.rows.get(f'spaces.s{seen.scene}.region', {}).get(area, {})
    polygon = row.get('region_coordinate', ())
    if row.get('region_id') != area or len(polygon) < 3 or not all(map(position, polygon)):
        return None
    x, _, z = seen.xyz
    inside = False
    x0, _, z0 = polygon[-1]
    for x1, _, z1 in polygon:
        if (z1 > z) != (z0 > z) and x < x1 + (z-z1)*(x0-x1)/(z0-z1):
            inside = not inside
        x0, z0 = x1, z1
    return inside


async def notify_regions_locked(world, player):
    """The client waits for these callbacks before reporting a trigger to us."""
    tw, body, view = world.tw, player.actor.body, player.view
    if CLIENT not in tw.rows:
        return
    scene = body.spaceno
    previous = getattr(view, 'jianghu_areas', frozenset())
    prior_scene = getattr(view, 'jianghu_area_scene', None)
    if prior_scene != scene:
        previous = frozenset()
    if not position(body.position):
        return
    areas = tw.rows[CLIENT].get('scene_range_in', {}).get(str(scene), ())
    seen = Observed(scene, body.position, 0, b'')
    active = frozenset(no for no in set(areas) if _inside(tw, seen, no))
    if previous != active:
        async with movement_delivery(player.session):
            for no in sorted(previous - active):
                await player.session.reply('area_tip_leave_area', no)
            for no in sorted(active - previous):
                await player.session.reply('area_tip_enter_area', no)
    view.jianghu_areas = active
    view.jianghu_area_scene = scene


def _reset(tw, definition, timestamp, now):
    kind = definition['reset_type']
    if kind == 0:
        limit = datetime(*definition['reset_time'], tzinfo=day_play.TZ).timestamp()
        return timestamp < limit <= now
    before, after = (day_play.game_day(tw, n) for n in (timestamp, now))
    if kind == 1:
        return before != after
    if kind == 2:
        return day_play.week_of(before) != day_play.week_of(after)
    if kind == 3:
        return (before.year, before.month) != (after.year, after.month)
    raise Rejected('unknown_world_reset')


def _clamp(value, definition):
    low, high = definition['value_range']
    return float(min(max(value, low), high))


def attribute(data, tw, now, key, npc=None):
    definition = _index(tw)[2][PLAYERS if npc is None else NPCS].get(key)
    if not definition:
        if npc is not None or not (path := _PATH.fullmatch(key)):
            return None
        root, field, index = path.groups()
        value = data.get(root, {}).get(field)
        if index:
            value = value.get(int(index)) if type(value) is dict else None
        return value if type(value) in (int, float, bool) else None
    if npc is None:
        values, times = (data.get(WORLD, {}).get(k, {}) for k in ('attr', 'reset_ts'))
    else:
        values, times = (data.get(JOURNAL, {}).get(k, {}).get(npc, {}) for k in ('npc_attributes', 'npc_times'))
    stamp = times.get(key)
    if not stamp or key not in values or _reset(tw, definition, stamp, now):
        return definition['default_value']
    if now < stamp:
        raise Rejected('world_clock_regression')
    value = values[key]
    cycle = definition.get('change_cycle')
    if cycle:
        value += ((now - stamp) // cycle) * definition['change_value']
    return _clamp(value, definition)


def _change(data, tw, seen, key, amount, npc=None):
    definition = _index(tw)[2][PLAYERS if npc is None else NPCS].get(key)
    if not definition or not math.isfinite(amount):
        raise Rejected('unknown_world_attribute')
    value = attribute(data, tw, seen.now, key, npc)
    if npc is None:
        values, times = (data.setdefault(WORLD, {}).setdefault(k, {}) for k in ('attr', 'reset_ts'))
    else:
        values, times = (data.setdefault(JOURNAL, {}).setdefault(k, {}).setdefault(npc, {})
                         for k in ('npc_attributes', 'npc_times'))
    values[key], times[key] = _clamp(value + amount, definition), seen.now


def _eligible(data, tw, seen, number, npc):
    row = tw.get(STATUS, number)
    if set(row) - _CONDITIONS:
        return False
    if row.get('player_school') and data['base']['school'] not in row['player_school']:
        return False
    if row.get('npc_no') and row['npc_no'] != npc:
        return False
    if row.get('weather') and data.get('weather', {}).get('current_weather') not in row['weather']:
        return False
    if row.get('player_buff') and seen.buffs.isdisjoint(row['player_buff']):
        return False
    if row.get('date'):
        start, end = (datetime(*t, tzinfo=day_play.TZ).timestamp() for t in row['date'])
        if not start <= seen.now < end:
            return False
    if row.get('scene_range') and not any(seen.scene == s and _inside(tw, seen, area)
                                          for s, area in row['scene_range']):
        return False
    if row.get('item_have'):
        owned = {item['No'] for _, item in item_entries(data.get(NORMAL_BAG, {})) if item['wrap_count'] > 0}
        if not owned.issuperset(row['item_have']):
            return False
    for field in ('player_attribute', 'npc_attribute'):
        if field in row:
            value = attribute(data, tw, seen.now, row[field], npc if field == 'npc_attribute' else None)
            low, high = row[field + '_section']
            if value is None or not low <= value < high:
                return False
    return True


def _rescue_complete(tw, scene, flow):
    """Require the unique escort cutscene, escort, final kill gate and
    both predecessors of OVER. OVER itself may still be scheduled.
    """
    from .dungeon_flow import CUTSCENE, NULLEVENT, OPEN_GAMEPLAY, OVER, WAIT_KILL
    events = tw.rows.get(f'spaces.s{scene}.event', {})

    def unique(kind, *, leads_to=None, terminal=False):
        matches = [k for k, v in events.items() if v.get('No') == kind
                   and v.get('serial_id') == k and (not terminal or not v.get('next_event'))
                   and (leads_to is None or leads_to in v.get('next_event', ()))]
        return matches[0] if len(matches) == 1 else None

    escort, end = unique(OPEN_GAMEPLAY), unique(OVER)
    if not escort or not end:
        return False
    unlock = unique(CUTSCENE, leads_to=escort)
    ending = unique(CUTSCENE, leads_to=end)
    gate = unique(WAIT_KILL, terminal=True)
    if not unlock or not ending or not gate:
        return False
    finish = unique(NULLEVENT, leads_to=ending)
    required = set(events[gate].get('monsters_id_detected', ()))
    return (positive(finish) and {unlock, escort, gate, finish, ending} <= flow.fired
            and bool(required) and len(required) == events[gate].get('number_killed')
            and required <= flow.killed and flow.ready_for_clear())


async def settle_xiayi_rescue_locked(world, player):
    """Server clear hook only. No collision or RPC may supply a verdict.

    xiayi_service:99 indexes xiayi_value by identity.craft_cultivate_level.
    SERVER_DRAFT_POLICY: once per eligible member. The event tables provide
    clear checks only. There is still no installed rescue entrance.
    """
    inst = world.dungeons.instance_for_player(player)
    pid = player.session.entity.wire_id
    if (not inst or inst.destroyed or inst.spaceno not in world.tw.rows['xiayi_rescue']
            or not inst.clear_time or pid not in inst.clear_pending or pid not in inst.members_in_space
            or pid in inst.departed or player.pending or not inst.flow
            or not _rescue_complete(world.tw, inst.spaceno, inst.flow)):
        raise Rejected('xiayi_rescue_requires_instance_completion')
    props = player.actor.properties
    skill = props.snapshot_root('identity', View.STORE).get('craft_cultivate_level')
    rule = world.tw.rows['xiayi_value'].get(skill)
    award = rule.get('award_no') if rule else None
    row = world.tw.rows['rewards'].get(award, {})
    if not positive(award) or rule.get('level_id') != skill or row.get('id') != award:
        raise Rejected('xiayi_rescue_unknown_award')
    level = props.snapshot_root('base', View.STORE)['level']
    config = world.app.config
    # reward_exp is absent from the archive. The existing opt-in curve
    # service is the only authority for a routine XP payment.
    if (not positive(row.get('source_no')) or row.get('exp_mode')
            or draft_rewards.amount(config, 'exp_id', row.get('exp_id'), level) is None):
        raise Rejected('reward_curve_missing.exp_id')

    def pay(data):
        credited = draft_rewards.grant_routine(data, world.tw, config, row)
        return str(credited).encode('ascii')

    key = 'xiayi:rescue:' + inst.space_id.hex()
    receipt = await world.change_locked(player, key, pay)
    async with movement_delivery(player.session):
        await world.flush_owner(player)
    await world.app.db.delivered(receipt)
    return receipt


def _reward(plan, tw, seen, reward, rng):
    from .kill_rewards import daily_group
    group = daily_group(tw, reward)
    if not group:
        raise Rejected('unknown_world_reward_limit')
    key, limit = group
    ledger = plan.data.setdefault(JOURNAL, {})
    days = ledger.setdefault('world_reward_day', {})
    counts = ledger.setdefault('world_reward_count', {})
    day = day_play.game_day(tw, seen.now).toordinal()
    if days.get(key, 0) > day or days.get(key) == day and counts.get(key, 0) >= limit:
        raise Rejected('world_reward_limit')
    try:
        day_play.roll(tw, reward, plan.data['base']['level'], rng, plan.drops)
    except day_play.Unsupported as exc:
        raise Rejected('unverified_world_reward') from exc
    counts[key] = counts.get(key, 0) + 1 if days.get(key) == day else 1
    days[key] = day


def _world_letter(plan, tw, seen, no):
    from .p9_jianghu_favor import index_mail
    sent = plan.data.setdefault(JOURNAL, {}).setdefault('world_mail', {})
    if no in sent:
        return
    row = tw.get('npc_emails', no)
    # These are story mail, including authors with no NPC favor pattern.
    if (row.get('mail_type') != 1 or set(row) - {
            'id', 'sender_npc', 'title', 'content', 'mail_type', 'if_top', 'display'}):
        raise Rejected('unverified_world_mail')
    sender = tw.get('npcs', row['sender_npc'])['npc_name']
    key = f'world:{mail.owner_key(seen.character)}:{no}'
    plan.letters.append(mail.prepare_record(
        tw, seen.character, title=row['title'], content=row['content'], sender=sender,
        sender_npc=row['sender_npc'], template_no=no, source='npc_favor',
        idempotency_key=key, now=seen.now))
    index_mail(plan.data, tw, no, seen.now)
    sent[no] = seen.now


def _effect(plan, tw, seen, number, source_wire, source_npc, rng, *, button=False):
    from . import p9_jianghu_guide as guide
    row = tw.get(EFFECTS, number)
    if set(row) - (_BUTTON_FUNCTIONS if button else _FUNCTIONS):
        raise Rejected(f'unsupported_world_function_{number}', outcome=TriggerFailure.UNSUPPORTED)
    if button and len(row) == 1:
        # An id-only function delegates to next_process. If every child
        # is ineligible, the click must not appear to have succeeded.
        return False
    npc = row.get('npc_no')
    if button and npc and npc != source_npc:
        raise Rejected('unmatched_button_actor')
    if button and row.get('npc_button_hide'):
        # A private spawn owns its slot mask until despawn. A public actor
        # cannot safely share an individual player's choice with bystanders.
        slot = plan.data.get(JOURNAL, {}).get('local_npcs', {}).get(npc)
        if (not slot or slot['scene'] != seen.scene or slot['expires'] <= seen.now
                or tw.get(EFFECTS, slot['function']).get('npc_local_create') != npc
                or slot.get('button_effect')):
            raise Rejected('unverified_button_visibility', outcome=TriggerFailure.UNSUPPORTED)
        slot['button_effect'] = number
    if button and 'token_deduct' in row:
        token, cost = row['token_deduct']
        if (token != money_exchange.TYPE_GOLD or not positive(cost)
                or tw.get('wealth_token_definition', token)['token_id'] != token
                or not row.get('npc_button_hide')):
            raise Rejected('unverified_button_cost', outcome=TriggerFailure.UNSUPPORTED)
        base = plan.data['base']
        if base.get('gold', 0) < cost:
            raise Rejected('world_button_gold', money_exchange.ERR_LACK_GOLD)
        base['gold'] -= cost
    if npc and npc != source_npc:
        wire = next((w for w, n in seen.nearby(row.get('range_max', tw.get(BASIC, 1)['range_max'])).items()
                     if n == npc), None)
    else:
        wire = source_wire
    if npc and not wire:
        # Multi-NPC rows contain a separate line for each visible actor.
        if not set(row).intersection({'player_attribute', 'npc_attribute', 'fetch_task_no'}):
            return False
        raise Rejected('missing_world_actor')
    for field in ('player_attribute', 'npc_attribute'):
        if field in row:
            if field == 'npc_attribute' and not npc:
                raise Rejected('missing_world_actor')
            names, amounts = row[field], row[field + '_change']
            if len(names) != len(amounts):
                raise Rejected('invalid_world_attribute_delta')
            for key, delta in zip(names, amounts):
                _change(plan.data, tw, seen, key, delta, npc if field == 'npc_attribute' else None)
    if 'fetch_task_no' in row:
        guide.offer(plan.data, tw, seen, row['fetch_task_no'])
    if aid := row.get('achievement'):
        achievement = tw.get('achievement', aid)
        if (achievement.get('world_function') != 1 or achievement.get('type') != 25
                or achievement.get('unit') != 1):
            raise Rejected('unverified_world_achievement')
        plan.data.setdefault('achievement', {})
        p8_achieve_book.finish_achievement(plan.data, tw, aid, seen.now)
    if reward := row.get('reward'):
        _reward(plan, tw, seen, reward, rng)
    if template := row.get('mail_id'):
        _world_letter(plan, tw, seen, template)
    for no in row.get('player_buff', ()):
        effect = tw.get('buffs', f'{no}_1')
        if (effect.get('offline_delete') != 1 or effect.get('rm_cond') not in (1, 15)
                or effect.get('rm_param', 0) <= 0):
            raise Rejected('unverified_world_buff')
        plan.buffs.append(no)
    if local := row.get('npc_local_create'):
        spec = tw.get('npcs', local)
        seconds = row.get('lifetime', tw.get(BASIC, 1)['lifetime'])
        if (spec.get('is_battle_type') or not position(row.get('npc_coordinate'))
                or not positive(seconds) or not math.isfinite(row.get('npc_yaw', 0))):
            raise Rejected('unverified_world_spawn')
        slots = plan.data.setdefault(JOURNAL, {}).setdefault('local_npcs', {})
        for no, entry in tuple(slots.items()):
            if entry['expires'] <= seen.now:
                del slots[no]
        slots[local] = dict(scene=seen.scene, function=number, expires=seen.now + seconds)
    if deleted := row.get('npc_delete'):
        slots = plan.data.get(JOURNAL, {}).get('local_npcs', {})
        entry = slots.get(deleted)
        if entry and entry['scene'] == seen.scene:
            del slots[deleted]

    def reply(event, payload):
        plan.messages.append(('world_common_result_client', dict(event=event, e_c=0, data=payload)))

    if row.get('npc_popo'):
        reply('npc_popo', dict(npc_id=wire, str=list(row['npc_popo']), duration=row['npc_popo_duration']))
    if row.get('npc_dialog'):
        reply('npc_dialog', dict(npc_id=wire, npc_dialog=list(row['npc_dialog']), duration=row['npc_dialog_duration']))
    if row.get('npc_anmi'):
        reply('npc_anmi', dict(npc_id=wire, anim=list(row['npc_anmi'])))
    if row.get('player_popo'):
        reply('player_popo', dict(player_popo=list(row['player_popo']), duration=row['player_popo_duration']))
    if row.get('black_text'):
        reply('black_text', dict(black_text=row['black_text'], black_text_duration=row['black_text_duration']))
    if row.get('player_anmi'):
        reply('player_anmi', list(row['player_anmi']))
    if row.get('dialogs_no'):
        if row['dialogs_no'] not in tw.rows.get(f'spaces.s{seen.scene}.dialog', {}):
            raise Rejected('unverified_world_dialog')
        reply('dialogs_no', row['dialogs_no'])
    for key in ('goto_id', 'cutscene'):
        if row.get(key):
            reply(key, row[key])
    return True


def _process(plan, tw, seen, number, wire, npc, rng, visited, *, button=False):
    if number in visited:
        raise Rejected('cyclic_world_process')
    visited = visited | {number}
    row = tw.get(PROCESSES, number)
    data = plan.data
    states = row.get('state', ())
    # Evaluate date metadata independently of condition order. R6 trigger
    # 394 needs both a buff and status 375's already closed 2022 window.
    for state in states:
        window = tw.get(STATUS, state).get('date')
        if window and seen.now >= datetime(*window[1], tzinfo=day_play.TZ).timestamp():
            plan.outcome = TriggerFailure.EXPIRED
            return False
    if (seen.now < data.get(JOURNAL, {}).get('process_until', {}).get(number, 0)
            or not all(_eligible(data, tw, seen, state, npc) for state in states)):
        if plan.outcome != TriggerFailure.EXPIRED:
            plan.outcome = TriggerFailure.CONDITION
        return False
    passed = rng.random() < row.get('probability', 1.0)
    effects = row.get('function' if passed else 'fail_function', ())
    applied = False
    for effect in effects:
        try:
            if _effect(plan, tw, seen, effect, wire, npc, rng, button=button and passed):
                applied = True
        except Rejected as exc:
            if exc.outcome is None:
                exc.outcome = (TriggerFailure.UNSUPPORTED if exc.reason.startswith('unverified_')
                               else TriggerFailure.CONDITION)
            raise
    if passed and row.get('next_process'):
        children = row['next_process']
        if weights := row.get('next_process_weight'):
            children = rng.choices(children, weights=weights)
        for child in children:
            if _process(plan, tw, seen, child, wire, npc, rng, visited):
                applied = True
                break
    if not applied and (effects or passed):
        raise Rejected('unavailable_world_effect', outcome=TriggerFailure.NO_EFFECT)
    # A failed probability roll still consumes its table-defined cooldown.
    if not applied:
        plan.outcome = TriggerFailure.NO_EFFECT
    if row.get('trigger_cd'):
        data.setdefault(JOURNAL, {}).setdefault('process_until', {})[number] = float(seen.now + row['trigger_cd'])
    return True


def trigger(plan, tw, seen, kind, match, rng):
    """Only invoke gift/task events after an authoritative debit or turn-in."""
    groups, triggers, _ = _index(tw)
    wire, npc, arg = match
    if kind != 'task_finish':
        allowed = tw.rows[CLIENT].get(kind, ())
        if kind == 'npc_range' and arg not in allowed.get(str(npc), ()):
            return False
        if kind == 'npc_chat' and npc not in allowed:
            return False
        if kind == 'scene_in' and arg not in allowed:
            return False
        if kind == 'player_expression' and arg not in allowed:
            return False
        if kind == 'npc_gift' and not any(arg in gift for gift in allowed.get(str(npc), ())):
            return False
        if kind.startswith('scene_range_') and arg[1] not in allowed.get(str(arg[0]), ()):
            return False
    for row in triggers.get(kind, ()):
        if row.get('npc_no') and npc not in row['npc_no']:
            continue
        if kind in ('npc_range', 'npc_chat'):
            if row[kind] != arg:
                continue
        elif arg not in row[kind]:
            continue
        no = row['id']
        if plan.outcome == TriggerFailure.NO_MATCH:
            plan.outcome = TriggerFailure.CONDITION if groups.get(no) else TriggerFailure.NO_EFFECT
        until = plan.data.get(JOURNAL, {}).get('trigger_until', {})
        if seen.now < until.get(no, 0):
            from .p12_growth_trade_gaps import cooling_group
            if cooling_group(tw, kind, match, until, seen.now):
                raise Rejected('world_cooldown', outcome=TriggerFailure.CONDITION)
            continue
        for number in groups.get(no, ()):
            if _process(plan, tw, seen, number, wire, npc, rng, set()):
                cooldown = max(row.get('cd', 0), row.get('trigger_cd', 0))
                if cooldown:
                    plan.data.setdefault(JOURNAL, {}).setdefault('trigger_until', {})[no] = float(seen.now + cooldown)
                return True
    return False


def dialog_buttons(tw, npc):
    """Only parse the exact archived call forms. Never evaluate client scripts."""
    def build():
        row = tw.rows['npcs'].get(npc, {})
        result = {}
        for slot in range(1, 6):  # NpcTalk._get_options_range:1159
            key = f'button_{slot}_'
            params = row.get(key + 'params')
            if (row.get(key + 'function') != 14 or not row.get(key + 'text')
                    or type(params) is not tuple or len(params) != 1 or not positive(params[0])):
                continue
            command = tw.rows.get('goto_btn_config', {}).get(params[0])
            if not command or command.get('id') != params[0]:
                continue
            match = _BUTTON_CALL.fullmatch(command.get('exec_func', ''))
            if match:
                number = int(match[1])
                delay = int(match[2] or 0) or tw.get(BASIC, 1)['button_cd']
                result[number] = (slot, delay)
        return result
    return story_engine._cached(tw, 'p9_dialog_buttons', npc, build)


def _button(plan, tw, seen, args, rng):
    number, delay = args
    if not positive(number) or type(delay) not in (int, float) or delay <= 0:
        raise Rejected('invalid_world_button')
    npc = seen.target(seen.dialog_id)
    route = dialog_buttons(tw, npc).get(number)
    if not route or delay != route[1]:
        raise Rejected('unmatched_world_button')
    slot = plan.data.get(JOURNAL, {}).get('local_npcs', {}).get(npc, {})
    if slot.get('button_effect') and route[0] in tw.get(EFFECTS, slot['button_effect'])['npc_button_hide']:
        raise Rejected('hidden_world_button')
    process = tw.get(PROCESSES, number)
    # A button authorizes only its own root. Passive trigger conditions
    # cannot be bypassed by naming a process on the wire.
    if process.get('trigger') or process.get('id') != number:
        raise Rejected('unverified_button_process', outcome=TriggerFailure.UNSUPPORTED)
    if not _process(plan, tw, seen, number, seen.dialog_id, npc, rng, set(), button=True):
        raise Rejected('unavailable_world_button', outcome=plan.outcome)
    if not seen.buffs.isdisjoint(plan.buffs):
        raise Rejected('world_button_buff_active')
    ledger = plan.data.setdefault(JOURNAL, {}).setdefault('process_until', {})
    ledger[number] = max(ledger.get(number, 0), float(seen.now + route[1]))


def _expression_actor(tw, seen, expression):
    # TriggerPlayerExpression sends no NPC. Join each matching process to
    # its region conditions and the NPC named by its own effects.
    groups, triggers, _ = _index(tw)
    candidates = set()
    for trigger_row in triggers.get('player_expression', ()):
        if expression not in trigger_row['player_expression']:
            continue
        for number in groups.get(trigger_row['id'], ()):
            process = tw.get(PROCESSES, number)
            regions = [region for n in process.get('state', ())
                       if (region := tw.get(STATUS, n).get('scene_range'))]
            if regions and all(any(s == seen.scene and _inside(tw, seen, area)
                                   for s, area in group) for group in regions):
                candidates.update(actor for k in process.get('function', ())
                                  if (actor := tw.get(EFFECTS, k).get('npc_no')))
    if len(candidates) != 1:
        raise Rejected('invalid_expression_region', outcome=TriggerFailure.RANGE)
    npc, = candidates
    nearby = seen.nearby(tw.get('npcs', npc)['dialog_distance'])
    wire = next((w for w, no in nearby.items() if no == npc), None)
    if not wire:
        raise Rejected('missing_expression_npc')
    return wire, npc


def _spawn_buffs(tw):
    """Recheck offline-deleted buffs shared by every region spawn path.
    A saved actor can outlive the buff that made it visible before logout.
    """
    def build():
        require(tw, (*TABLES, CLIENT, 'buffs'))
        result = {}
        for process in tw.rows[PROCESSES].values():
            if not tw.rows[TRIGGERS].get(process.get('trigger'), {}).get('scene_range_in'):
                continue
            for effect in process.get('function', ()):
                npc = tw.get(EFFECTS, effect).get('npc_local_create')
                if not npc:
                    continue
                groups = {group for n in process.get('state', ())
                          if (group := tw.get(STATUS, n).get('player_buff'))}
                result.setdefault(npc, groups).intersection_update(groups)
        return {npc: tuple(group for group in groups if all(
            tw.rows['buffs'].get(f'{no}_1', {}).get('offline_delete') for no in group))
                for npc, groups in result.items() if groups}
    return story_engine._cached(tw, 'p9_spawn_buffs', None, build)


def request(plan, tw, seen, name, args, rng):
    operation = name.removeprefix('rpc_bigjianghu_')
    kind = _NAMES.get(operation)
    journal = plan.data.get(JOURNAL, {})
    wire = npc = None
    if operation == 'button_click':
        return _button(plan, tw, seen, args, rng)
    if kind == 'player_expression':
        arg, = args
        if not positive(arg) or arg != seen.expression:
            raise Rejected('invalid_world_expression')
        wire, npc = _expression_actor(tw, seen, arg)
    elif kind == 'npc_range':
        wire, arg = args
        if type(arg) not in (int, float) or not math.isfinite(arg) or arg <= 0:
            raise Rejected('invalid_world_radius')
        npc = seen.target(wire, arg)
        if any(seen.buffs.isdisjoint(group) for group in _spawn_buffs(tw).get(npc, ())):
            raise Rejected('watch_shift_ended')
    elif kind == 'npc_chat':
        wire, = args
        npc = seen.target(wire)
        if seen.dialog_id != wire:
            raise Rejected('world_dialog_not_open')
        arg = 1
    elif kind == 'scene_in':
        arg, = args
        if not positive(arg) or seen.scene != arg or journal.get('scene') == arg:
            raise Rejected('invalid_scene_edge')
    elif operation == 'leave_space':
        scene, = args
        if not positive(scene) or journal.get('scene') != scene or seen.scene == scene:
            raise Rejected('invalid_scene_edge')
        require(tw, TABLES)
        journal.pop('scene')
        journal.pop('regions', None)
        return
    elif kind in ('scene_range_in', 'scene_range_out'):
        scene, area = args
        entering = kind == 'scene_range_in'
        if (not positive(scene) or scene != seen.scene or not positive(area)
                or _inside(tw, seen, area) is not entering
                or (journal.get('regions', {}).get(area) == scene) == entering):
            raise Rejected('invalid_region_edge')
        arg = scene, area
    else:
        raise Rejected('unsupported_world_event')
    if not trigger(plan, tw, seen, kind, (wire, npc, arg), rng):
        # Several genuine scene_range_out notifications have no process.
        # Their only effect is closing the matching server-observed edge.
        if (kind != 'scene_range_out'
                or area not in tw.rows[CLIENT][kind].get(str(scene), ())):
            raise Rejected('no_eligible_world_process', outcome=plan.outcome)
    if kind == 'scene_in':
        journal = plan.data.setdefault(JOURNAL, {})
        journal['scene'] = seen.scene
        journal.pop('regions', None)
    elif kind in ('scene_range_in', 'scene_range_out'):
        if area not in tw.rows[CLIENT]['scene_range_out'].get(str(scene), ()):
            return
        journal = plan.data.setdefault(JOURNAL, {})
        regions = journal.setdefault('regions', {})
        if entering:
            regions[area] = seen.scene
        else:
            regions.pop(area)

def route_points(row):
    """spaces.s*.patrol has numbered point1..N, sometimes also point_num."""
    keys = sorted(int(k[5:]) for k in row if k.startswith('point') and k[5:].isdigit())
    if keys != list(range(1, len(keys) + 1)):
        return ()
    points = tuple(row[f'point{k}'] for k in keys)
    return points if len(points) >= 2 and all(map(position, points)) else ()


@dataclass
class Patrol:
    """DetourPatrolController.tick:81–122 reverses mode 0, wraps mode 1.

    SERVER_DRAFT_POLICY: interpolate authored segments at npcs.patrol_velocity
    with stop_time at each waypoint. No navmesh shortcuts or client positions.
    """
    actor: Actor
    points: tuple
    speed: float
    stop: float
    mode: int
    stamp: float
    index: int = 0
    direction: int = 1
    waiting: float = 0.
    paused: bool = False

    def advance(self, now, paused):
        elapsed = max(0., now - self.stamp)
        self.stamp = now
        was_paused, self.paused = self.paused, paused
        if paused or was_paused:
            return
        # Bound catch-up work after an unobserved map has been idle.
        for _ in range(2 * len(self.points)):
            if elapsed <= self.waiting:
                self.waiting -= elapsed
                return
            elapsed -= self.waiting
            self.waiting = 0.
            start, end = self.actor.body.position, self.points[self.index]
            length = math.dist(start, end)
            if length:
                fraction = min(1., self.speed * elapsed / length)
                xyz = tuple(x + (y - x) * fraction for x, y in zip(start, end))
                self.actor.body = Stationary(xyz, math.atan2(end[0] - start[0], end[2] - start[2]))
                if fraction < 1.:
                    return
                elapsed -= length / self.speed
            self.waiting = self.stop
            self.index += self.direction
            if not 0 <= self.index < len(self.points):
                if self.mode == 0:
                    self.direction *= -1
                    self.index += 2 * self.direction
                else:
                    self.index = 0


def _patrols(world, scene, now):
    # Only a loaded, unconditional same-scene placement can start a route.
    routes = world.tw.rows.get(f'spaces.s{scene}.patrol')
    if not routes:
        return {}
    if getattr(world, '_patrol_tw', None) is not world.tw:
        world._patrol_tw, world._patrols = world.tw, {}
    if scene not in world._patrols:
        actors = {a.placement: a for a in world.entrance_npcs.get(scene, {}).values()}
        current = world._patrols[scene] = {}
        for serial, point in world.tw.rows.get(f'spaces.s{scene}.npc', {}).items():
            if (point.get('is_loaded') != 1 or not position(point.get('position'))
                    or any(k in point for k in ('task_no', 'task_conditions', 'show_condition',
                                                 'hide_condition', 'load_time', 'destroy_time'))):
                continue
            no = point['npc_no']
            npc = world.tw.rows['npcs'].get(no, {})
            route = routes.get(npc.get('route_id'))
            if (not route or route.get('route_id') != npc.get('route_id')
                    or npc.get('patrol_type') != 1 or npc.get('loop_mode') not in (0, 1)
                    or not npc.get('patrol_velocity', 0) > 0):
                continue
            points = route_points(route)
            if not points:
                continue
            actor = actors.get(serial)
            if actor is None:
                battle = npc.get('is_battle_type') == 1
                entity = world.app.entity('BattleNpc' if battle else 'Npc', new_id())
                data = dict(No=no, serial_id=serial)
                if not battle:
                    data['base'] = dict(GraphParameters={})
                actor = Actor(entity, Properties(entity.guid, NPC, LIVE_VERSION, data),
                              Stationary(point['position'], point['orientation']), serial, no)
            if actor.template == no:
                current[actor.guid] = Patrol(actor, points, npc['patrol_velocity'],
                                             npc.get('stop_time', 0), npc['loop_mode'], now)
    return world._patrols[scene]


def patrol_candidates(world, scene):
    now = time.monotonic()
    patrols = _patrols(world, scene, now)
    if not patrols:
        return {}
    paused = set()
    for player in world.players.values():
        if player.actor.body.spaceno != scene or player.pending:
            continue
        state = getattr(player, 'b3_story', None)
        if not state:
            continue
        wire = state.get('local', {}).get('paused')
        if wire and state.get('epoch') == (player.view.epoch, scene, player.space_id):
            if any(guid in player.view.members and path.actor.entity.wire_id == wire
                   and math.dist(player.actor.body.position, path.actor.body.position) <= NPC_RADIUS
                   for guid, path in patrols.items()):
                paused.add(wire)
            else:
                state['local'].pop('paused', None)
    for movement in patrols.values():
        movement.advance(now, movement.actor.entity.wire_id in paused)
    return {k: v.actor for k, v in patrols.items()}


def candidates(world, viewer, scene_id):
    """Project authored local spawns onto this viewer only, including after reconnect."""
    props = viewer.actor.properties
    view = getattr(viewer, 'view', None)
    if not view or viewer.actor.body.spaceno != scene_id:
        return {}
    shared = patrol_candidates(world, scene_id)
    if not props.has_root(JOURNAL):
        return shared
    now = time.time()
    slots = props.snapshot_root(JOURNAL, View.STORE).get('local_npcs', {})
    cache, actors = getattr(view, 'jianghu_actors', {}), {}
    for npc, entry in slots.items():
        if entry['scene'] != scene_id or entry['expires'] <= now:
            continue
        key = npc, entry['function'], entry['expires']
        row = world.tw.rows.get(EFFECTS, {}).get(entry['function'])
        if (not row or row.get('npc_local_create') != npc or not position(row.get('npc_coordinate'))
                or npc not in world.tw.rows['npcs']):
            continue
        actor = cache.get(key)
        choice = entry.get('button_effect')
        hidden = list(world.tw.get(EFFECTS, choice)['npc_button_hide']) if choice else []
        if actor is None:
            entity = world.app.entity('Npc', new_id())
            fields = dict(No=npc, serial_id=0, base=dict(GraphParameters={}))
            if hidden:
                fields[WORLD] = dict(attr=dict(npc_button_hide=hidden))
            state = Properties(entity.guid, _PRIVATE_NPC, LIVE_VERSION, fields)
            pose = Stationary(row['npc_coordinate'], float(row.get('npc_yaw', 0)))
            actor = Actor(entity, state, pose, None, npc)
        elif hidden and not actor.properties.has_root(WORLD):
            with actor.properties.edit() as fields:
                fields[WORLD] = dict(attr=dict(npc_button_hide=hidden))
        actors[key] = actor
    view.jianghu_actors = actors
    return shared | {actor.guid: actor for actor in actors.values()}

def local_range(tw, scene, xyz, radius):
    """world_common_aoi_manager:141/224. A local wire ID has no shared identity.

    SERVER_DRAFT_POLICY: resolve only one unambiguous authored spawn within
    the requested configured radius. Never publish this ID to another viewer.
    """
    if (type(radius) not in (float, int) or not math.isfinite(radius) or radius <= 0
            or not position(xyz) or CLIENT not in tw.rows):
        return None

    def build():
        enabled = tw.rows[CLIENT]['npc_range']
        rows = []
        for row in tw.rows.get(f'spaces.s{scene}.npc', {}).values():
            if (row.get('is_loaded') != 1 or not position(row.get('position'))
                    or any(k in row for k in ('task_no', 'task_conditions', 'show_condition', 'hide_condition'))):
                continue
            ranges = enabled.get(str(row['npc_no']), ())
            if ranges:
                rows.append((row, ranges))
        return rows

    candidates = story_engine._cached(tw, 'p9_local_range', scene, build)
    nearby = [row for row, ranges in candidates if radius in ranges and math.dist(xyz, row['position']) <= radius]
    return nearby[0] if len(nearby) == 1 else None
