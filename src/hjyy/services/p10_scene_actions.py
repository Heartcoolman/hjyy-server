"""TW 63.1.1.79 action requests and local weather. server-only draft.

* main_player._out_of_stuck:411,442 takes no client destination.
  sync_monster.change_in_water:50,65 uses keyword eid, st, position. 0/1
  signal enter/leave water and 2/3 enter/leave deep water. No direct reply.
* state_navigating:167,1329 and state_follow:71,379 toggle the mounted
  navigation flag. physics.reset_navi_speed:951 multiplies by navigate_speed_key,
  ride.get_navigate_speed:892 by navigate_speed_up.
* weather_service:109,130,200,275 and imp_weather:17 use WeatherProp,
  weather_do_event({event:2,data:{server_open}}), result 1 for world_map:307,
  and a separate weather data cache. ChangeWeather:11 is cutscene-only.
* skill/shoot.py:51,57,102,134,291 sends skill ID before graph, anim, position
  and G_YAW. state_shoot:46,66 leaves BEFORE interrupt (0, interrupt_skills
  or next_skill). A bullet_skill does not set _need_leave.
  SyncAnim:33,154 consumes Anim/AnimEnd from sync_by_id. Damage and cooldown
  still require Combat.begin. This service never casts a user-supplied skill.
* state_exact_emotion:65,104,108,237, state_boat:121, action_panel:174 and
  character_service:353. Target, begin and end are separate calls. The peer
  worker sync_exact_emotion:17,33 needs only emotion_id, never pending model IDs.

SERVER_DRAFT_POLICY: open-world entrance recovery has a local cooldown. Water
reports reconcile visual motion only. Weather rotates through scene-authored
choices locally; a cutscene can change its owner's eligible instance only.
"""

import math
import time

from . import combat, mounts, skill_panel
from .movement import MoveError
from .outfits import OutfitError, Outfits
from .p10_scene import (Refused, close_to, commit, deliver, engaged, finish, mobile,
                        realm, root)
from .tw_contracts import sync_event

_WEATHER_SECONDS = 15 * 60
_UNSTUCK_SECONDS = 60


def _fields(raw):
    if type(raw) is not dict or len(raw) > 4:
        raise Refused('bad_dictionary')
    result = {}
    for name, value in raw.items():
        if type(name) is bytes and name.isascii():
            name = name.decode('ascii')
        if type(name) is not str or name in result:
            raise Refused('bad_field')
        result[name] = value
    return result


def _matches(text, expected):
    return type(expected) is str and expected and text in (expected, expected.encode('utf8'))


async def _unstuck(world, player, data, now):
    body = player.actor.body
    scene = world.tw.rows['scene_info'].get(body.spaceno, {})
    pos = scene.get('entrance')
    if (not pos or len(pos) != 3 or scene.get('space_type') != 0 or not mobile(player)
            or engaged(player) or root(player, 'fall').get('is_during_recover')
            or data.unstuck_until > now or player.story_movie):
        raise Refused('cannot_relocate')
    try:
        await world.transform_locked(player, tuple(pos), float(body.yaw), source='out_of_stuck')
    except MoveError as exc:
        raise Refused('unsafe_destination') from exc
    data.unstuck_until = now + _UNSTUCK_SECONDS
    data.last_y, data.dropped = pos[1], 0.0
    end_emotion(player, data)
    _end_shot(player, data, now)


def _swim(world, player, args, now):
    wire, code, position = args
    monster = combat.visible(world, player, wire)
    if (type(code) is not int or not 0 <= code <= 3 or monster is None
            or monster.entity.kind != 'Monster' or monster.body.retired
            or monster.body.resolving or player.combat.dead
            or not close_to(position, monster.body.position, 1.5)):
        raise Refused('bad_swimmer')
    reports = realm(world).swimming
    previous = reports.get(monster.guid)
    if previous and previous[3] > now and previous[0] != player.actor.guid:
        raise Refused('another_swim_observer')
    water, deep = previous[1:3] if previous and previous[3] > now else (False, False)
    change = ((True, deep), (False, False), (True, True), (water, False))[code]
    if change == (water, deep):
        return
    start, count = (previous[4], previous[5] + 1) if previous and previous[4] + 1 > now else (now, 1)
    if count > 8:  # SERVER_DRAFT_POLICY: bound contradictory water reports per actor.
        raise Refused('excessive_swim_changes')
    # No player report ever changes the monster's authoritative location,
    # movement budget, aggro, HP, rewards, home point or attack eligibility.
    reports[monster.guid] = (player.actor.guid, *change, now + 5, start, count)
    monster.sync(sync_event('ChangePos'), dict(pos=list(monster.body.position),
                                               yaw=float(monster.body.yaw)))


async def _speed(world, player, data, flag):
    if type(flag) is not bool:
        raise Refused('bad_navigation_flag')
    mount, inventory = mounts._snapshot(player)
    number = inventory['dress_mount']
    if not mount['is_riding'] or not mounts._valid(inventory, number, int(time.time())):
        raise Refused('not_mounted')
    if flag and (mounts.blocked(player) or player.combat.in_battle):
        raise Refused('cannot_navigate')
    patch = mounts.live_speed(world, player, mount=mount, data=inventory, navigating=flag)
    speed = patch['move_data']['speed']
    if not math.isfinite(speed) or speed <= 0:
        raise Refused('invalid_speed')
    if mounts.speed_changed(player, patch):
        if player.travel:
            player.travel.reconcile_rate(player, time.monotonic())
        receipts = await commit(world, [(player, patch)])
        await finish(world, receipts, player)
    data.navigating = number if flag else 0


def _weather(world, data=None):
    current = realm(world)
    slot = int(time.time()) // _WEATHER_SECONDS
    if current.weather_slot != slot:
        table = world.tw.rows.get('weather_info', {})
        result = {}
        for no, scene in world.tw.rows['scene_info'].items():
            primary = scene.get('weather_type')
            sequence = (primary, *scene.get('weather_id', ()))
            valid = tuple(i for i in dict.fromkeys(sequence) if i in table)
            if valid:
                result[no] = valid[(slot + no) % len(valid)] if scene.get('weather_change_mode') else valid[0]
        current.weather, current.weather_slot = result, slot
    if data is not None and data.weather_slot != slot:
        data.override = None
    return current.weather, slot


def initial_weather(world, scene):
    return _weather(world)[0].get(scene) if world.tw.rows.get('weather_info') else None


async def _refresh_weather(world, player, data, *, force=False):
    table, slot = _weather(world, data)
    if not force and data.weather_slot == slot:
        return
    # WeatherProp:14-15 and WeatherService:109-136,162-164 are owner-only.
    # Space events override this instance, never the realm or the next scene.
    manager = getattr(world, 'dungeons', None)
    instance = manager.instance_for_player(player) if manager else None
    flow = getattr(instance, 'flow', None)
    if flow and flow.weather in world.tw.rows.get('weather_info', {}):
        data.override = flow.weather
    selected = data.override if data.override is not None else table.get(data.scene)
    current = root(player, 'weather')
    delta = {}
    if selected is not None and current.get('current_weather') != selected:
        delta['current_weather'] = selected
    hour = (flow.time_setting if flow else None) or 0
    if current.get('fuben_shichen', 0) != hour:
        delta['fuben_shichen'] = hour
    if delta:
        receipts = await commit(world, [(player, {'weather': delta})])
        await finish(world, receipts, player)
    data.weather_slot = slot


async def _weather_request(world, player, data, name, args):
    if name == 'weather_get_server_open':
        # SERVER_DRAFT_POLICY: the local realm opens with its first scene.
        return await deliver(player, 'weather_do_event', dict(event=2, data={'server_open': realm(world).opened}))
    if name == 'change_space_weather':
        number, = args
        scene = world.tw.get('scene_info', data.scene)
        if (type(number) is not int or number not in world.tw.rows.get('weather_info', {})
                or number not in (scene.get('weather_type'), *scene.get('weather_id', ()))
                or scene.get('space_type') != 1 or not player.story_movie):
            raise Refused('unverified_cutscene_weather')
        _, slot = _weather(world, data)
        old = data.weather_slot, data.override
        data.weather_slot, data.override = slot, number
        try:
            await _refresh_weather(world, player, data, force=True)
        except Exception:
            data.weather_slot, data.override = old
            raise
        return
    if args and (type(args[0]) is not int or args[0] not in (0, -1)):
        raise Refused('bad_weather_selector')
    await _refresh_weather(world, player, data)
    table, _ = _weather(world, data)
    if not table:
        raise Refused('missing_weather_info')
    result = {no: value for no, value in table.items()
              if world.tw.get('scene_info', no).get('is_weather_displayed')}
    if data.override is not None:
        result[data.scene] = data.override
    payload = dict(data={'weather': result})
    if args and args[0] == 0:
        payload['event'] = 1
    await deliver(player, 'weather_do_event', payload)


def _shot_row(world, player, number):
    if type(number) is not int:
        raise Refused('bad_shoot_id')
    tw, base, learned = world.tw, root(player, 'base'), root(player, 'skills')
    row = tw.rows.get('shoot', {}).get(number)
    native = skill_panel.native(tw, base['school'], number)
    skill = tw.rows['avatar_skill_base'].get(number, {})
    if (not row or row.get('no') != number or not native or native.get('skill_slot') != 'fly_skill_1'
            or base['level'] < max(native['level'], skill.get('learn_level', 0))
            or tw.get('school_to_jump_skill', base['school'])['skill_id'] != number
            or number not in learned.get('slot', ()) or number not in learned
            or root(player, 'fall').get('is_disabled') or player.combat.dead
            or root(player, 'mount').get('is_riding') or engaged(player)):
        raise Refused('unauthorized_shoot')
    return row


def _end_shot(player, data, now):
    if data.shoot:
        number, _, sent = data.shoot
        data.last_shot = number, now + 2.0
        data.shoot = None
        if sent:
            player.actor.sync(sync_event('AnimEnd'), {}, owner=False)


def _shoot(world, player, data, name, args, now):
    if name == 'combat_leave_shoot':
        _end_shot(player, data, now)
        return
    if name == 'combat_enter_shoot':
        number, = args
        row = _shot_row(world, player, number)
        if data.shoot and data.shoot[1] > now:
            if number != data.shoot[0]:
                raise Refused('already_shooting')
            return
        if data.shoot:
            _end_shot(player, data, now)
        end_emotion(player, data)
        data.last_shot = None
        data.shoot = number, now + row['duration'], False
        return
    if name == 'rpc_shoot_interrupt':
        number, next_id = args
        row = _shot_row(world, player, number)
        if type(next_id) is not int or next_id not in (0, row.get('next_skill'), *row.get('interrupt_skills', ())):
            raise Refused('bad_interrupt_skill')
        if data.shoot and data.shoot[0] == number:
            _end_shot(player, data, now)
        if not data.last_shot or data.last_shot[0] != number or data.last_shot[1] < now:
            raise Refused('stale_interrupt')
        data.last_shot = None
        return
    if not data.shoot or now >= data.shoot[1]:
        raise Refused('not_shooting')
    number, deadline, sent = data.shoot
    row = _shot_row(world, player, number)
    packet = _fields(args[0])
    variables = _fields(packet.get('variables'))
    yaw = variables.get('G_YAW')
    if (packet.keys() != {'graph', 'anim', '_pos_', 'variables'} or variables.keys() != {'G_YAW'}
            or type(yaw) not in (int, float) or not -math.tau <= yaw <= math.tau
            or not _matches(packet['graph'], row.get('graph'))
            or not _matches(packet['anim'], row.get('anim'))
            or not close_to(packet['_pos_'], player.actor.body.position, 2.0)):
        raise Refused('unverified_animation')
    if not sent:
        # Never relay arbitrary paths, effect IDs, entity IDs, yaw or coordinates.
        player.actor.sync(sync_event('Anim'), dict(
            graph=row['graph'], anim=row['anim'], _pos_=list(player.actor.body.position),
            variables={'G_YAW': float(player.actor.body.yaw)}), owner=False)
        data.shoot = number, deadline, True


def end_emotion(player, data):
    data.aimed = None
    if data.emotion:
        player.actor.sync(sync_event('ExactEmotionEnd'), {}, owner=False)
        data.emotion = None


def _allowed(world, player, number):
    if type(number) is not int or number <= 0 or player.combat.dead or player.combat.in_battle:
        return False
    info = world.tw.rows.get('action_infos', {}).get(number)
    if not info or info.get('no') != number or info.get('if_couple') or info.get('if_skill'):
        return False
    pendant = info.get('equip_pendant')
    equipped = root(player, 'equip_views').get('dress_views', {})
    if pendant and not set(pendant).intersection(equipped):
        return False
    talent = info.get('talent_id')
    if talent:
        return talent in root(player, 'character').get('talent', {}).values()
    suit = info.get('equip_fashion_suit')
    if suit:
        try:
            members = Outfits(world.tw).suit(suit, base=root(player, 'base'))
        except OutfitError:
            return False
        if not set(members).issubset(equipped):
            return False
    emotion = root(player, 'emotion')
    return (not info.get('unlock_stuff') or number in emotion.get('unlock_emotions', {})
            or number in emotion.get('temp_emotions', ()))


def _target(world, player, wire, extra):
    if type(wire) is not bytes or not wire or extra.keys() - {'to_npc_no'}:
        raise Refused('bad_emotion_target')
    peer = next((v.actor for v in player.view.members.values() if v.actor.entity.wire_id == wire), None)
    if not peer or not close_to(peer.body.position, player.actor.body.position, 12.0):
        raise Refused('emotion_target_not_visible')
    candidates = world.candidates(player.actor.body.spaceno, viewer=player)
    if candidates.get(peer.guid) is not peer:
        raise Refused('stale_emotion_target')
    if peer.entity.kind in ('Npc', 'NPC', 'BattleNpc'):
        no = extra.get('to_npc_no')
        if type(no) is not int or no != peer.template:
            raise Refused('wrong_emotion_npc')
    elif peer.entity.kind not in ('Avatar', 'Monster') or extra:
        raise Refused('bad_emotion_entity')
    return peer.guid


def _emotion(world, player, data, name, args, now):
    number = args[0]
    if name == 'emotion_end':
        if type(number) is not int or number < 0 or data.emotion and number not in (0, data.emotion[0]):
            raise Refused('stale_emotion')
        end_emotion(player, data)
        return
    if data.shoot or not _allowed(world, player, number):
        raise Refused('unavailable_emotion')
    if name == 'rpc_emotion_to':
        target = _target(world, player, args[1], _fields(args[2]))
        data.aimed = number, target, now + 2.0
        return
    aimed = data.aimed
    target = None
    if aimed and aimed[0] == number and now < aimed[2]:
        target = aimed[1]
        if target not in player.view.members:
            raise Refused('lost_emotion_target')
    data.aimed = None
    if data.emotion and data.emotion[0] == number and target in (None, data.emotion[1]):
        return
    end_emotion(player, data)
    data.emotion = number, target, now + 60
    player.actor.sync(sync_event('ExactEmotion'), dict(emotion_id=number), owner=False)


async def handle(world, player, data, name, args):
    now = time.monotonic()
    if name == 'navigate_out_of_stuck':
        await _unstuck(world, player, data, now)
    elif name == 'rpc_monster_swim_change':
        _swim(world, player, args, now)
    elif name == 'rpc_check_change_move_speed':
        await _speed(world, player, data, *args)
    elif name in ('weather_get_all_spaces_data', 'weather_get_server_open', 'change_space_weather'):
        await _weather_request(world, player, data, name, args)
    elif name in ('rpc_emotion_to', 'emotion_begin', 'emotion_end'):
        _emotion(world, player, data, name, args, now)
    else:
        _shoot(world, player, data, name, args, now)


async def tick(world, player, data, now):
    if data.shoot:
        if data.shoot[1] <= now or player.combat.dead or player.pending:
            _end_shot(player, data, now)
        else:
            try:
                _shot_row(world, player, data.shoot[0])
            except Refused:
                _end_shot(player, data, now)
    if data.emotion:
        number, target, expires = data.emotion
        if (expires <= now or not _allowed(world, player, number)
                or target is not None and target not in player.view.members):
            end_emotion(player, data)
    if data.navigating:
        mount = root(player, 'mount')
        if not mount.get('is_riding') or mount.get('used_mount') != str(data.navigating):
            data.navigating = 0
        elif player.combat.in_battle or mounts.blocked(player):
            # An immobilizing effect can cancel navigation on the combat tick.
            # Keep the correction in memory alongside the effect itself.
            patch = mounts.live_speed(world, player, mount=mount, navigating=False, boost=False)
            mounts.refresh_live(player, patch)
            data.navigating = 0
    current = realm(world)
    for guid, entry in list(current.swimming.items()):
        if entry[3] <= now:
            del current.swimming[guid]
    if world.tw.rows.get('weather_info'):
        await _refresh_weather(world, player, data)
