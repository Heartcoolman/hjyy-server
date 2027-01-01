"""Deterministic TW story selection and checks. See docs/tw_chapter.md."""
import math

from hjyy.sync.live import FieldError
from . import equipment, level_cap, story_engine, task_materials
from .task_items import NormalItems, TaskItems
from .tables import TableError, positive, position

START, NEXT, END, SHIP = 15229, 15251, 15250, 74
ENTERED = 'finish_enter_trap'
DESTINATION = 'finish_target_position'
EVENT = 'finish_task_event'
CUTSCENE = 'finish_animation'
LETTER = 'finish_open_letter'
DIALOG = 'finish_dialog'
KILLS = 'kill_special_monsters_num'
MONSTER_SHOW = 'finish_monster_show'
NORMAL = 'normal_monsters_num'
DEBATE = 'finish_debate'
FOLLOW = 'finish_follow_npc'
PINTU = 'finish_pintu'
GAMEPLAY = 'finish_gameplay'
# mini_task_panel/task_request_data/const.py:87 -> normal.py:24–32,43–59.
# The UI indexes this map by gameplay number, never by task or UI index.
PLAY_TIMES = 'task_play_finish_times'
NORMAL_Q = 'finish_normal_question'
COLLECT = 'need_collection_stuff_num'
HAND_IN = 'finish_hand_in_npc'
NORMAL_HAND = 'finish_hand_normal_stuffs'
AFTER_TASKS = 'after_task_nos'
# npc_manager.py:20,405–423. The interaction check uses squared 3D distance.
NPC_RADIUS = 5
REQUESTS = {'finish_task_position': DESTINATION, 'try_finish_task_event': EVENT,
            'finish_task_animation': CUTSCENE, 'finish_npc_dialog': DIALOG,
            'finish_task_open_letter': LETTER, 'finish_task_debate': DEBATE,
            'task_try_finish_follow_npc': FOLLOW, 'finish_task_pintu': PINTU,
            'finish_task_gameplay': GAMEPLAY, 'finish_task_normal_question': NORMAL_Q}
# common/consts/task_const.py:14–63.
REQUIRED = {ENTERED: 24, DESTINATION: 26, EVENT: 20, CUTSCENE: 32, DIALOG: 10,
            KILLS: 7, NORMAL: 6, LETTER: 50, DEBATE: 31, FOLLOW: 75, PINTU: 40,
            GAMEPLAY: 53, NORMAL_Q: 33, COLLECT: 55, HAND_IN: 25, NORMAL_HAND: 25}
# task_const.E_TASK_* and avatar/tasks.Task. These are separate from the
# action/activity notifications which contain no proof of task completion.
PHOTO = 'finish_task_photo'
REQUIRED.update(finish_task_access_interface=35, finish_answer_poetry=30,
                finish_task_token=65, finish_interact_npc=96, finish_avatar_interactive=78,
                finish_task_fashion=79, finish_player_type=81, finish_task_photo=89)
_INT_FIELDS = frozenset({EVENT, GAMEPLAY, NORMAL_Q, PHOTO})
_MAP_FIELDS = frozenset({KILLS, NORMAL, COLLECT})
# task_materials.progress derived counters synced alongside inventory grants.
DERIVED_MAPS = frozenset({'normal_stuffs_num', 'normal_stuffs_num_need', 'need_stuffs_num',
                          'seller_stuff_num'})


def route(tw, school):
    """Validate both edges of each school branch and stop at the chapter boundary."""
    entry = tw.rows['xinshou_info'].get(school)
    if not entry:
        # Manual two-trap trials predate school-dependent progression.
        return (START, NEXT)
    start, end = entry['task_start'], entry['task_finish']
    if ((start, end) != (START, END) or tw.get('chapter_task_end_no', end)['task_start'] != start
            or entry['school'] != school):
        raise TableError('xinshou_info', school, reason='chapter_bounds')
    chain, number = [], start
    while True:
        row = tw.get('tasks', number)
        if (row['no'] != number or number in chain or row.get('parallel_universes') != SHIP
                or row.get('chapter_no') != 1 or row.get('task_type') != 1
                or school not in row.get('school_no', (school,))
                or (chain and chain[-1] not in row.get('pre_task', ()))
                or (not chain and row.get('pre_task'))):
            raise TableError('tasks', number, reason='invalid_story_link')
        chain.append(number)
        if number == end:
            return tuple(chain)
        options = [n for n in row.get('post_task', ()) if school in
                   tw.get('tasks', n).get('school_no', (school,))]
        if len(options) != 1:
            raise TableError('tasks', number, reason='ambiguous_story_branch')
        number = options[0]


def school_landing(tw, school):
    """Use the next main task's fetch point without accepting that task."""
    options = [n for n in tw.get('tasks', END).get('post_task', ())
               if school in tw.get('tasks', n).get('school_no', ())]
    if len(options) != 1 or school not in tw.rows['xinshou_info']:
        raise TableError('tasks', END, reason='ambiguous_school_exit')
    number, = options
    task = tw.get('tasks', number)
    scene, xyz = task.get('fetch_space_no'), task.get('fetch_space_position')
    if (task.get('no') != number or task.get('pre_task') != (END,)
            or task.get('task_type') != 1 or task.get('school_no') != (school,)
            or not positive(scene) or scene in (19, SHIP) or not position(xyz)):
        raise TableError('tasks', number, reason='invalid_school_exit')
    return scene, xyz


def quotas(row, field=KILLS):
    name = 'kill_special_monsters_no' if field == KILLS else 'normal_monsters_no'
    return dict(zip(row.get(name, ()), row.get(field, ()), strict=True))


def _collect_targets(row):
    nos, nums = row.get('need_collection_stuff_no', ()), row.get('need_collection_stuff_num', ())
    return dict(zip(nos, nums))


def requirements(tw, row):
    from . import tasks
    goals = tuple(_objectives(tw, row))
    if goals:
        yield from goals
    elif ((row.get('task_type') == 1 and row.get('chapter_no') in tasks.MAIN)
          or (row.get('task_type') == 2 and row.get('chapter_no') in tasks.EXTRA)
          or (row.get('task_type') == 7 and 'branch_task_data' in tw.rows
              and tasks.is_task(tw, row.get('no')))):
        # Standalone monologues such as 92124 have no finish_npc_no.
        # An event or trap with a slide already has its own completion callback.
        dialog = tw.rows.get('finish_task_dialogs', {}).get(row['no'])
        if dialog and dialog.get('type') == 2:
            yield DIALOG


def _objectives(tw, row):
    from . import tasks
    if row.get('letter_no'):
        # StateOpenLetter.enter:15, _close_letter_callback:45 and
        # _try_show_letter:48 bind the same callback for the dynamic UI.
        number = row['letter_no']
        letter = tw.get('task_letters', number)
        kind = letter.get('type', 1)
        if (letter.get('no') != number
                or tw.get('task_letters_template', kind).get('type_no') != kind):
            raise TableError('task_letters', number, reason='unsupported_letter')
        yield LETTER
    if row.get('target_trap'):
        yield ENTERED
    if row.get('target_position'):
        yield DESTINATION
    if row.get('event_npc_no'):
        yield EVENT
    for key in (KILLS, NORMAL):
        if row.get(key):
            yield key
    if row.get('need_collection_stuff_no'):
        yield COLLECT
    # task_checker._check_hand_in_item_finish requires finish_hand_in_npc only
    # when receiver_id is set. Items without a receiver_id are auto-recycled or
    # verified against inventory at settlement (check_need_find_stuff reads
    # the derived normal_stuffs_num maps).
    if row.get('receiver_id') and (row.get('normal_stuffs_no') or row.get('need_stuffs_no')):
        yield HAND_IN
    # TaskService:1146–1161 and NpcTalk:819–843 also report the monologue
    # after opening a letter. A trap slide is a separate type of dialog.
    if row.get('finish_npc_no') or row.get('letter_no'):
        dialog = tw.rows.get('finish_task_dialogs', {}).get(row['no'])
        if dialog and dialog.get('type') == 2:
            yield DIALOG
    if row.get('ques_argue_no'):
        yield DEBATE
    if row.get('follow_npc_id'):
        yield FOLLOW
    if row.get('need_pintu'):
        yield PINTU
    if row.get('task_play_finish'):
        yield GAMEPLAY
    if row.get('ques_bank_no') and row.get('ques_num'):
        yield NORMAL_Q
    if 1 in row.get('animation_type', ()):
        yield CUTSCENE
    yield from tasks.extra_requirements(row)


# common/consts/task_const.py:431–492 maps these events to the single
# task_play_finish column. The client reports other UI games directly.
PLAY_EVENTS = {'E_BATH_TASK_FINISH': 25, 'E_EQUIP_CHARACTER_FACE': 20, 'E_TASK_AGREE': 27}


def play_quota(row):
    games, counts = row.get('task_play_finish'), row.get('task_play_finish_times', (1,))
    if (type(games) is not tuple or len(games) != 1 or not positive(games[0])
            or type(counts) is not tuple or len(counts) != 1 or not positive(counts[0])):
        raise TableError('tasks', row['no'], 'task_play_finish_times', 'invalid_play_quota')
    return counts[0]


def advance_play(item, row, game):
    if type(game) is not int or row.get('task_play_finish') != (game,):
        return False
    count = item.get(GAMEPLAY, 0)
    if count >= play_quota(row):
        return False
    item[GAMEPLAY] = count + 1
    item[PLAY_TIMES] = {game: count + 1}
    return True


def missing(tw, row, item):
    for key in requirements(tw, row):
        if key in _MAP_FIELDS:
            targets = quotas(row, key) if key in (KILLS, NORMAL) else _collect_targets(row)
            if any(item.get(key, {}).get(no, 0) < count for no, count in targets.items()):
                yield key
        elif key == GAMEPLAY:
            if item.get(key, 0) < play_quota(row):
                yield key
        elif key == PHOTO:
            if item.get(key, 0) != row['photo_num']:
                yield key
        elif key == NORMAL_Q:
            # Task schema default is -1 (unanswered); >= 0 means answered percent.
            if item.get(key, -1) < int(bool(row.get('ques_all_right'))):
                yield key
        elif not item.get(key):
            yield key


def has_monster_camera(row):
    # TW tasks[15238] -> monster_camera[1]. No other TW task sets monsters_scene.
    return bool(row.get('monsters_scene') and row.get('special_monsters_world')
                and row.get('special_monsters_no'))


def validate(tw, item, row):
    fields = set(item) - {'No', 'ID', 'state', AFTER_TASKS} - DERIVED_MAPS
    # Camera playback is optional. It cannot count towards the kill objective.
    if PLAY_TIMES in fields:
        games = row.get('task_play_finish', ())
        if (len(games) != 1 or GAMEPLAY not in fields
                or item[PLAY_TIMES] != {games[0]: item[GAMEPLAY]}):
            raise FieldError(('tasks_data',), 'invalid_play_times')
        fields.remove(PLAY_TIMES)
    if MONSTER_SHOW in fields:
        if item[MONSTER_SHOW] is not True or item['state'] != 3 or not has_monster_camera(row):
            raise FieldError(('tasks_data',), 'invalid_monster_camera')
        fields.remove(MONSTER_SHOW)
    if NORMAL_HAND in fields:
        # finish_hand_normal_stuffs accompanies a completed normal hand-in.
        if item[NORMAL_HAND] is not True or item.get(HAND_IN) is not True or not row.get('normal_stuffs_no'):
            raise FieldError(('tasks_data',), 'invalid_objective')
        fields.discard(NORMAL_HAND)
    derived = set(item) & DERIVED_MAPS
    if any(not row.get('normal_stuffs_no' if k == 'normal_stuffs_num_need'
                       else k.removesuffix('_num') + '_no') for k in derived):
        raise FieldError(('tasks_data',), 'invalid_objective')
    for key in derived:
        value = item[key]
        if (type(value) is not dict
                or any(type(n) is not int or n <= 0 or type(c) is not int or c < 0
                       for n, c in value.items())):
            raise FieldError(('tasks_data',), 'invalid_objective')
    if AFTER_TASKS in item and (type(item[AFTER_TASKS]) is not list
                                or any(type(n) is not int for n in item[AFTER_TASKS])):
        raise FieldError(('tasks_data',), 'invalid_objective')
    # TaskService.finish_task_debate:1545. The private checkpoint must
    # name a terminal branch of this question, even after a cold restore.
    if (row.get('task_type') == 1 and (AFTER_TASKS in item or DEBATE in item)
            and (item.get(DEBATE) is not True or AFTER_TASKS not in item
                 or tuple(item[AFTER_TASKS]) not in story_engine.valid_debate_branches(
                     tw, row.get('ques_argue_no')))):
        raise FieldError(('tasks_data',), 'invalid_debate_branch')
    try:
        objectives = tuple(requirements(tw, row))
    except TableError as exc:
        raise FieldError(('tasks_data',), 'unsupported_objective') from exc
    if (not fields <= set(objectives) or fields and item['state'] != 3
            or any(item[k] is not True for k in fields - _INT_FIELDS - _MAP_FIELDS)
            or EVENT in fields and item[EVENT] != 1):
        raise FieldError(('tasks_data',), 'invalid_objective')
    if GAMEPLAY in fields and (not positive(item[GAMEPLAY]) or item[GAMEPLAY] > play_quota(row)):
        raise FieldError(('tasks_data',), 'invalid_objective')
    if PHOTO in fields and (not positive(item[PHOTO]) or item[PHOTO] > row['photo_num']):
        raise FieldError(('tasks_data',), 'invalid_objective')
    if NORMAL_Q in fields and (type(item[NORMAL_Q]) is not int or item[NORMAL_Q] not in (0, 1)):
        raise FieldError(('tasks_data',), 'invalid_objective')
    # Legacy island rows and strict prologue keep prefix ordering; generic rows allow
    # independent objectives (e.g. hand-in + trap) in client-reported order.
    from . import island_story
    if island_story.contains(tw, row.get('no')) and fields != set(objectives[:len(fields)]):
        raise FieldError(('tasks_data',), 'out_of_order_objective')
    for field in fields & {KILLS, NORMAL}:
        target = quotas(row, field)
        if any(type(n) is not int or n not in target or type(done) is not int or not 0 < done <= target[n]
               for n, done in item[field].items()):
            raise FieldError(('tasks_data',), 'invalid_kill_count')
    if COLLECT in fields:
        target = _collect_targets(row)
        if any(type(n) is not int or n not in target or type(done) is not int or not 0 < done <= target[n]
               for n, done in item[COLLECT].items()):
            raise FieldError(('tasks_data',), 'invalid_kill_count')


def destination(tw, row, key):
    """Only use coordinates from the exact active row or its linked table."""
    try:
        if key == ENTERED:
            trap = tw.get(f"spaces.s{row['trap_space_no']}.trap", row['target_trap'])
            return trap['position'], row['trap_space_no']
        if key == DESTINATION:
            return row['target_position'], row['target_space']
        if key == EVENT:
            no = row['event_npc_no']
            if no == row.get('need_event_no') and tw.get('npcs', no)['npc_id'] == no:
                return row['event_npc_pos'], row['event_npc_world']
        if key == DIALOG and row.get('finish_npc_no'):
            scene = story_engine.dialog_scene(tw, row)
            table = f'spaces.s{scene}.npc'
            hits = [v['position'] for v in tw.rows.get(table, {}).values()
                    if v.get('npc_no') == row['finish_npc_no']]
            if len(hits) == 1:
                return hits[0], scene
    except (TableError, KeyError, TypeError):
        pass
    raise TableError('tasks', row['no'], reason='no_unambiguous_location')


def in_range(tw, row, key, scene, xyz):
    from . import island_story
    legacy = row.get('parallel_universes') == SHIP or island_story.contains(tw, row.get('no'))
    try:
        target, space = destination(tw, row, key)
    except TableError:
        return story_engine.in_range_generic(tw, row, key, scene, xyz)
    radius = NPC_RADIUS if key in (EVENT, DIALOG) else tw.get('npc_navigate', 1)['find_npc_radius']
    if scene == space and position(target) and math.dist(xyz, target) <= radius:
        return True
    if not legacy:
        return story_engine.in_range_generic(tw, row, key, scene, xyz)
    return False


def _world_normal_items(world, tw):
    items = getattr(world, 'normal_items', None)
    return items if items is not None else NormalItems.load(tw)


def _world_task_items(world, tw):
    items = getattr(world, 'task_items', None)
    return items if items is not None else TaskItems.load(tw)


class RewardError(FieldError):
    """A failed payout invalidates the entire detached task edit."""


def _grant_gear(state, tw, number, amount, *, bind=0):
    # equipment.grant checks the slot, durability, attributes and free index.
    # Propagate every failure, including a missing template or invalid slot.
    if not positive(number) or not positive(amount):
        raise RewardError((equipment.BAG,), 'invalid_reward_amount')
    equipment.initialize(state, tw)
    bag = state[equipment.BAG]
    for _ in range(amount):
        before = len(bag)
        key = equipment.grant(state, tw, number)
        if len(bag) != before + 1 or bag.get(key, {}).get('No') != number:
            raise RewardError((equipment.BAG,), 'missing_equipment_grant')
        if bind:
            bag[key]['bind'] = 1


def _pairs(numbers, counts):
    if type(numbers) is not tuple or type(counts) is not tuple or len(numbers) != len(counts):
        raise RewardError(('tasks_data',), 'invalid_reward_shape')
    if not all(map(positive, numbers + counts)):
        raise RewardError(('tasks_data',), 'invalid_reward_amount')
    return tuple(zip(numbers, counts))


def school_items(tw, row, school):
    """AdventureUtil:115 indexes ordinary boxes by school-1. Sparse gear
    lists identify the recipient by equips.school_require instead.
    """
    groups = row.get('reward_stuff_by_school_no', ())
    counts = row.get('reward_stuff_by_school_num', ())
    if not groups and not counts:
        return ()
    if (type(groups) is not tuple or type(counts) is not tuple
            or len(groups) != len(counts) or not positive(school)):
        raise RewardError(('tasks_data',), 'invalid_school_groups')
    matches = []
    for index, (numbers, amounts) in enumerate(zip(groups, counts), 1):
        items = _pairs(numbers, amounts)
        required = {tw.rows['equips'].get(no, {}).get('school_require') for no in numbers} - {None, 0}
        if len(required) > 1 or not items or not all(map(positive, required)):
            raise RewardError(('tasks_data',), 'invalid_school_group')
        if (next(iter(required)) if required else index) == school:
            matches.append(items)
    if len(matches) > 1 or not matches and school <= len(groups):
        raise RewardError(('tasks_data',), 'ambiguous_school_group')
    # No recipient group in the archive (notably the tenth school on
    # nine-box rows). Never substitute another school's items.
    return matches[0] if matches else ()


def _grant_item(state, world, no, amount):
    from .day_play import split_bound
    tw = world.tw
    real, bind = split_bound(no, tw)
    if real in tw.rows['stuff_items']:
        _world_normal_items(world, tw).grant(state, real, amount, bind=bind)
    elif real in tw.rows['task_stuffs']:
        _world_task_items(world, tw).grant(state, real, amount, bind=bind)
    elif real in tw.rows['equips']:
        _grant_gear(state, tw, real, amount, bind=bind)
    else:
        raise TableError('tasks', no, reason='unknown_reward_template')


def _table_reward(state, world, key, cap, *, task, grant_tokens):
    from .p12_growth_trade_gaps import reward_row
    from . import p8_achieve_book, p8_mingge
    tw, base = world.tw, state['base']
    reward = reward_row(tw, key)
    if not positive(key) or reward.get('id') != key:
        raise TableError('rewards', key, reason='invalid_reward_id')
    # A task may retire only when all of its configured channels are supported.
    # Non-task callers also use this helper to project just fixed items/money.
    attr = 'zhijie_zengjia_guding_xingge'
    if task and not any(reward.get(k) for k in (
            'fixed_stuff', 'random_stuff_list', 'sub_reward_list', 'extra_reward_list',
            'gamescore', 'gold', 'silver', 'exp', attr)):
        raise TableError('rewards', key, reason='empty_task_reward')
    if (reward.get('is_random') or reward.get('random_stuff_list') or reward.get('sub_reward_list')
            or reward.get('extra_reward_list') or reward.get('reward_level_limit')):
        if grant_tokens is not None:
            raise TableError('rewards', key, reason='unsupported_reward_channel')
        if not task and reward.get('is_random'):
            return
        if reward is not tw.get('rewards', key):
            raise TableError('rewards', key, reason='unsupported_switched_roll')
        roll = p8_achieve_book.roll_reward(tw, key, base['level'])
        if roll.gaps:
            raise TableError('rewards', key, reason='unsupported_reward_channel')
        items = roll.items
        amounts = dict(gold=roll.gold, silver=roll.silver, exp=roll.exp)
    else:
        if grant_tokens is not None:
            # RewardPack._add_level_mode_part_in_sys_d:1241–1246 pairs each
            # token type with a level curve. Only its owner can settle it.
            reward = dict(reward)
            pairs = _pairs(reward.pop('token_type'), reward.pop('token_id'))
            grant_tokens(base, pairs)
        if task and set(reward) - (p8_achieve_book._META_COLUMNS | {
                'fixed_stuff', 'gold', 'silver', 'exp', attr, 'notice_id',
                'gamescore', 'reward_change_type', 'extra_reward_list', 'reward_level_limit'}):
            raise TableError('rewards', key, reason='unsupported_reward_channel')

        def amount(value):
            if type(value) is int and value >= 0:
                return value
            if (type(value) is tuple and len(value) in (1, 2)
                    and all(type(x) is int and x >= 0 for x in value) and value[0] <= value[-1]):
                # Preserve the reviewed deterministic lower bound for standalone previews.
                return p8_achieve_book.RANDOM.randint(*value) if task and len(value) == 2 else value[0]
            raise TableError('rewards', key, reason='invalid_reward_amount')

        items = [(entry[0], amount(entry[1:])) for entry in reward.get('fixed_stuff', ())]
        if reward.get('gamescore'):
            from . import mail
            scores = [(token, amount((low, high))) for token, low, high in reward['gamescore']]
            mail.apply_reward(world, state, {'tokens': scores})
        amounts = {name: amount(reward.get(name, 0)) for name in ('gold', 'silver', 'exp')}
    for no, count in items:
        if not positive(no) or not positive(count):
            raise TableError('rewards', key, reason='invalid_reward_item')
        _grant_item(state, world, no, count)
    # SERVER_DRAFT_POLICY: the new-player personality flow starts at the
    # character_finish_new_progress transition. Preserve its zero initial
    # axes (character_attr.init_val) before that transition.
    if reward.get(attr) and state.get('character', {}).get('new_progress_state'):
        # RewardPack:1030 and CharacterProp.character_values (owner + persistent).
        root = state['character'] = state.get('character', {}).copy()
        root['character_values'] = root.get('character_values', {}).copy()
        values = p8_mingge._ensure_root(state)['character_values']
        for number, delta in reward[attr]:
            limits = tw.get('character_attr', number)
            if not positive(number) or type(delta) is not int:
                raise TableError('rewards', key, reason='invalid_character_reward')
            value = values.get(number, 0) + delta
            values[number] = max(limits['down_limit'], min(value, limits.get('up_limit', value)))
    _grant_base(base, tw, amounts, cap)


def _grant_base(base, tw, row, cap):
    for key in ('gold', 'silver', 'exp'):
        value = row.get(key, 0)
        if type(value) is not int or value < 0:
            raise RewardError(('base', key), 'invalid_reward_amount')
        if not value:
            continue
        if key == 'exp':
            level_cap.grant_exp_capped(tw, base, value, cap)
        else:
            base[key] = base.get(key, 0) + value


def award(state, world, row, *, grant_tokens=None):
    """Stage all payout roots before publication, including multi-item gear rows."""
    tw = world.tw
    config = getattr(getattr(world, 'app', None), 'config', None)
    cap = level_cap.realm_cap(tw, config)
    # Item writers replace their roots. Equipment inserts into its existing bag.
    trial = state.copy()
    trial['base'] = state['base'].copy()
    if equipment.BAG in state:
        trial[equipment.BAG] = state[equipment.BAG].copy()
    try:
        _grant_base(trial['base'], tw, row, cap)
        for no, amount in _pairs(row.get('reward_stuffs_no', ()), row.get('reward_stuffs_num', ())):
            _grant_item(trial, world, no, amount)
        for no, amount in school_items(tw, row, trial['base'].get('school')):
            _grant_item(trial, world, no, amount)
        for no, amount in _pairs(row.get('reward_task_stuffs_no', ()), row.get('reward_task_stuffs_num', ())):
            _world_task_items(world, tw).grant(trial, no, amount)
        if 'reward_table_no' in row or grant_tokens is not None:
            _table_reward(trial, world, row['reward_table_no'], cap, task='task_type' in row,
                          grant_tokens=grant_tokens)
    except RewardError:
        raise
    except (ValueError, KeyError, TypeError, IndexError) as exc:
        raise RewardError(('tasks_data',), getattr(exc, 'reason', 'invalid_reward')) from exc
    state['base'].update(trial.pop('base'))
    state.update(trial)
