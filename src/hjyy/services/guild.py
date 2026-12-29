"""TW guild core: force count, list, create, leave and disband.

Android verified: force counts and guild list (docs/wave_android.md).
Other paths remain server-only draft.

Tables (63.1.1.79):
* gameplay_opening_rule[3].level = 10 gates create and join
  (get_create_guild_level). The hidden group record 52 (level 27) is not a gate.
* guild_base[1]: start_level 1 is the new guild's level, zongzhi_length 50,
  apprentice_level_max 5, establish_cost 1000000.
* guild_level[L], guild_op_permission[title]. GuildForceFloat._refresh_list_view
  (guild_force_float.py:255) selects forces_info.guild_choose_pos == 1, also
  used by guild_creation_popup._refresh_force_ui. guild_force_info[1..3]
  is a separate table and none of those keys are creation options.
* force_const_config[1] (HD/bin_table/index165#190): force_new_coefficient and
  force_guild_difference_value 6. Refuse creation if either table is absent.

Client:
* guild_creation_popup: name <= 6 chars, all U+4E00..U+9FA5; slogan required;
  cost = misc.get_guild_create_cost(...) compared with base.gold and sent as
  gold_num. establish_fee 5000000 has no verified payer or currency and is not
  charged.
* common/misc.py:2636 check_force_full, :2645 get_guild_force_rank,
  :2677 get_guild_create_cost.
* imp_guild.py: replies are (e_c, back_rpc, info); back_rpc is the method name
  on G.service.guild. __cc_guild__ replaces the client GuildObj, {} clears it.
* text_msg[109393], shown by the quit dialog: leaving freezes 50% of guild
  contribution (player_base freeze_guild_dkp). Odd values round the frozen part
  down (inference).

Gaps kept: force_const_config.guild_quit_cooldown = 60 has no unit or client
reader and is not enforced; 109348 concerns ongoing guild activities; no
kick/disband freeze or building-score freeze proven; event log not written.
"""
import asyncio
import sqlite3
import time
from uuid import uuid4
from weakref import WeakKeyDictionary

from hjyy.protocol.entity_id import new_id
from hjyy.services.movement import movement_delivery
from hjyy.storage import guild as store
from hjyy.sync import guild as sync
from hjyy.sync.schema import View

OK = 0
NUM_INVALID = 110004
NO_GUILD_DATA = 110020
NEED_REFRESH = 110021
ALREADY_IN_GUILD = 110022
INVALID_NAME = 110023
INVALID_INTRO = 110024
FORMAL_FULL = 110025
APPRET_FULL = 110026
CREATOR_LEVEL_LOW = 110028
JOINER_LEVEL_LOW = 110029
NO_SUCH_GUILD = 110030
ALREADY_APPLIED = 110031
REQUEST_HANDLED = 110032
LEADER_CANNOT_QUIT = 110035
PERMISSION_DENIED = 110037
MEM_NOT_IN_GUILD = 110038
TITLE_FULL = 110039
TITLE_ABOVE_SELF = 110040
TITLE_SELF = 110041
TITLE_SAME = 110042
TITLE_APPRET = 110047
PARA = 110092
NAME_TAKEN = 110099
GOLD_NOT_ENOUGH = 110118
HAS_GUILD_CANNOT_INVITE = 110153
ALREADY_IN_OTHER_GUILD = 110158
NOT_LEADER = 110162
INVITEE_LEVEL_LOW = 110188
FORCE_NOT_IN_TABLE = 109271
FORCE_NUM_LIMIT = 109273
INVITE_OTHER_HOST = 109470
CANNOT_KICK_FOUNDER = 116072

LEADER, DEPUTY, FORMAL, APPRET = 1, 2, 100, 200
ALL_FORCES = -1
MAX_REQUESTS = 50            # GUILD_MAX_REQ_LIST_NUM
MAX_PLAYER_REQUESTS = 500    # GUILD_MAX_REQ_LIST_NUM_FOR_PLAYER
NAME_LENGTH = 6              # LENGTH_LIMIT_FOR_TITLE in the popup

# guild_consts.META_INFO_REASON: list fields by get_guild_list reason.
LIST_FIELDS = {
    1: ('priority', 'seq', 'intro', 'name', 'level', 'formal_mem_num', 'activeness',
        'leader_name', 'leader_id', 'leader_hostnum', 'gid_force', 'low_freeze_days',
        'hostnum', 'joining_requirements'),
    2: ('priority', 'gid_force', 'ts', 'seq', 'intro', 'name', 'level', 'online_num',
        'hire_guest_num', 'gid_medal_bg', 'gid_medal_color_level', 'gid_medal_text',
        'leader_name', 'next_assault_time', 'cur_assault_end_time', 'formal_mem_num',
        'found', 'low_maintain', 'self_assault_time', 'hostnum'),
    3: ('priority', 'seq', 'gid_medal_bg', 'gid_medal_color_level', 'gid_medal_text',
        'name', 'level', 'formal_mem_num', 'title_id', 'leader_name', 'leader_id',
        'hire_guest_num', 'activeness', 'intro', 'gid_force', 'hostnum'),
    4: ('priority', 'seq', 'name', 'level', 'formal_mem_num', 'leader_name', 'gid_force',
        'hostnum', 'alliance_enemy', 'leader_id', 'leader_hostnum'),
}
MIRRORED = ('gid', 'name', 'seq', 'hostnum', 'gid_force', 'gid_title', 'gid_mem_list',
            'leader_id', 'req_info', 'guild_join_time', 'guild_quit_time')

_LOCKS = WeakKeyDictionary()


class GuildError(Exception):
    """A refused operation. Raising inside ``store.atomic`` rolls it back."""

    def __init__(self, code):
        super().__init__(code)
        self.code = code


def guild_lock(world):
    """Serialises membership writes. Order: guild lock, then one player lock."""
    lock = _LOCKS.get(world)
    if lock is None:
        lock = _LOCKS[world] = asyncio.Lock()
    return lock


def present(world, player):
    return (world.players.get(player.actor.guid) is player
            and player.session.state == 'IN_GAME' and getattr(player.session, 'char', None) is not None
            and player.actor.properties.entity_id == player.session.char.id)


def actor(session):
    world = session.app.world
    player = world.players.get(session.entity.guid)
    if player is None or player.session is not session or not present(world, player) \
            or player.pending:
        return None, None
    return world, player


def online(world):
    """{raw character id: player}."""
    return {p.session.char.id: p for p in world.players.values() if present(world, p)}


def steward_candidates(world, player):
    """TW 63.1.1.79 server-only draft. Shared only by members of one residence.

    local_npc_manager:548 and common/misc:2283 skip spaces.s10001.npc[1,2]:
    neither npcs[10002,10003] has npc_show/chang_task_1 or local_npc_with_task.
    Task 11023 needs the second resident for dialogue, 11037 for delivery.
    In World.candidates apply limit_sit_visibility to members before adding these NPCs.
    """
    from . import cycled_tasks, dungeon_actors
    if player is None or not player.space_id:
        return {}
    tw, gid = world.tw, player.space_id
    loop = tw.get('loop_task', cycled_tasks.GUILD_LOOP)
    scene = loop['npc_space']
    props = player.actor.properties
    if (player.actor.body.spaceno != scene or not props.has_root(sync.ROOT)
            or props.snapshot_root(sync.ROOT, View.STORE).get('gid') != world.app.codec.wire(gid)):
        return {}
    wanted = {loop['npc_id']}
    if props.has_root('tasks_data'):
        task = props.snapshot_root('tasks_data', View.OWNER).get(str(cycled_tasks.GUILD_LOOP), {})
        row = tw.rows['tasks'].get(task.get('No'), {})
        if row.get('find_space_no') == scene:
            wanted.add(row.get('talk_npc_no'))
        if row.get('receiver_space_id') == scene:
            wanted.add(row.get('receiver_id'))
    if not hasattr(world, '_guild_residents'):
        world._guild_residents = {}
    cache = world._guild_residents.setdefault(gid, {})
    actors = {}
    for row in tw.rows[f'spaces.s{scene}.npc'].values():
        no = row['npc_no']
        if no not in wanted or dungeon_actors.client_owns_npc(tw, row):
            continue
        if no not in cache:
            cache[no] = dungeon_actors._npc(world, row)
            cache[no].instance_wide = False
        actor = cache[no]
        actors[actor.guid] = actor
    return actors


async def transact(world, player, operation, *args):
    """The caller holds the guild lock. Recheck the actor after both waits.

    Only shared tables change here. Keep the initiating session reserved until
    SQLite finishes and release its lock before refreshing any other member.
    """
    async with player.lock:
        if not present(world, player) or player.pending:
            raise GuildError(NEED_REFRESH)
        return await world.app.db.chat(store.atomic, operation, *args)


def ready(player):
    """False until main control adds sync.guild.ROOTS to the live schema."""
    return sync.ROOT in player.actor.properties.schema.children


def has_base_field(player, name):
    return name in player.actor.properties.schema.children['base'].children


def base_of(player):
    return player.actor.properties.snapshot_root('base', View.STORE)


def gap(session, name, reason):
    session.app.gaps.record('guild', name, reason, session=session)


def text(value):
    """Wire strings arrive as UTF-8 bytes."""
    if type(value) is bytes:
        try:
            return value.decode('utf-8')
        except UnicodeDecodeError:
            return None
    return value if type(value) is str else None


def parse_id(world, value):
    try:
        return world.app.codec.parse(value)
    except (ValueError, TypeError):
        return None


def permits(tw, title, operation):
    """common/property_define/avatar/guild.py is_guild_title_has_op_auth."""
    row = tw.rows.get('guild_op_permission', {}).get(title)
    return bool(row is not None and row.get(operation))


def priority(tw, title):
    """Smaller is higher. Unknown titles rank last."""
    return tw.get('guild_op_permission', title)['priority']


def title_limit(tw, level, title):
    """get_guild_title_max_num: guild_level[level][title_max_num_design_name]."""
    column = tw.get('guild_op_permission', title)['title_max_num_design_name']
    return tw.get('guild_level', level).get(column, 0)


def full_code(db, tw, record, title):
    """Return the capacity error for one more member with this title, else None."""
    apprentices = store.title_count(db, record['gid'], APPRET)
    if title == APPRET:
        return APPRET_FULL if apprentices >= title_limit(tw, record['level'], APPRET) else None
    # formal_mem_num counts every non-apprentice (get_title_num).
    formal = store.member_count(db, record['gid']) - apprentices
    return FORMAL_FULL if formal >= title_limit(tw, record['level'], FORMAL) else None


def force_rank(force_id, counts):
    """get_guild_force_rank: (rank from most, -rank from fewest), ties share a rank."""
    if force_id not in counts:
        return len(counts) + 1, -1
    own = counts[force_id]
    ascending = sorted(counts.values())
    return ascending[::-1].index(own) + 1, -(ascending.index(own) + 1)


def create_cost(tw, config, force_id, counts):
    """get_guild_create_cost. A force matching both ranks pays the plain cost."""
    positive, negative = force_rank(force_id, counts)
    ratio = None
    for number, value in config['force_new_coefficient']:
        if number in (positive, negative):
            if ratio is not None:
                ratio = 1
                break
            ratio = value
    return int(tw.get('guild_base', 1)['establish_cost'] * (1 if ratio is None else ratio))


def force_full(force_id, counts, config):
    """check_force_full against the smallest force."""
    return (force_id in counts
            and counts[force_id] >= min(counts.values()) + config['force_guild_difference_value'])


def force_config(tw):
    return tw.rows.get('force_const_config', {}).get(1)


def force_ids(tw):
    return tuple(sorted(key for key, row in tw.rows.get('forces_info', {}).items()
                        if row.get('guild_choose_pos') == 1))


def counts_for(db, tw, hostnum):
    """Include empty selectable forces for the client's min/max comparisons."""
    found = store.force_counts(db, hostnum)
    return {force: found.get(force, 0) for force in force_ids(tw)}


def valid_name(name):
    return 0 < len(name) <= NAME_LENGTH and all('\u4e00' <= c <= '\u9fa5' for c in name)


def mirror(db, codec, pid):
    """avatar.guild membership fields derived from the database."""
    member = store.membership(db, pid)
    requests = {codec.wire(gid): at for gid, at in store.requests_of(db, pid).items()}
    departed = store.quit_at(db, pid)
    if member is None:
        values = {k: v for k, v in sync.blank().items() if k in MIRRORED}
        values.update(req_info=requests, guild_quit_time=departed)
        return values
    gid, title, joined_at = member
    record = store.guild(db, gid)
    return {'gid': codec.wire(gid), 'name': record['name'], 'seq': record['seq'],
            'hostnum': record['hostnum'], 'gid_force': record['gid_force'],
            'gid_title': title, 'gid_mem_list': [codec.wire(p) for p in store.member_ids(db, gid)],
            'leader_id': codec.wire(record['leader']), 'req_info': requests,
            'guild_join_time': joined_at, 'guild_quit_time': departed}


def guild_base(codec, record, members, online_ids, found=0):
    """The ``base`` map of _make_new_guild_raw_data."""
    by_pid = {m['pid']: m for m in members}
    leader, founder = by_pid.get(record['leader']), by_pid.get(record['founder'])
    apprentices = sum(m['title'] == APPRET for m in members)
    return {
        'name': record['name'], 'intro': record['intro'], 'seq': record['seq'],
        'level': record['level'], 'hostnum': record['hostnum'],
        'gid_force': record['gid_force'], 'ts': record['created_at'],
        'founder_id': codec.wire(record['founder']), 'founder_hostnum': record['hostnum'],
        'founder_name': founder['nickname'] if founder else '',
        'leader_id': codec.wire(record['leader']), 'leader_hostnum': record['hostnum'],
        'leader_name': leader['nickname'] if leader else '',
        'formal_mem_num': len(members) - apprentices, 'appret_mem_num': apprentices,
        'online_num': sum(m['pid'] in online_ids for m in members),
        'activeness': 0, 'found': found, 'build': 0, 'hire_guest_num': 0, 'title_id': 0,
        'vs_gid': '', 'low_maintain': 0, 'low_activeness': 0, 'low_freeze_days': 0,
        'next_assault_time': 0, 'self_assault_time': 0, 'cur_assault_end_time': 0,
        'gid_medal_bg': '2', 'last_gid_medal_bg': '2', 'gid_medal_color_level': 1,
        'gid_medal_text': '幫', 'free_change_medal_text_num': 0, 'auto_combine_flag': True,
    }


def _earned(record, pid, joined):
    saved = record.get('dkp_accum', {}).get(pid)
    return saved['amount'] if saved and saved['joined'] == joined else 0


def reward_commit(tw, pid, gid, tokens, *, score=0):
    """Keep a provable minimum for avatar/guild:1931 get_one_mem_dkp_accum.

    Only ring and meditation earnings recorded since joining count here. A
    legacy wallet, frozen points or prior membership are not evidence.
    """
    from . import b2_guild_force, guild_rewards
    credit = guild_rewards.guild_commit(tw, pid, gid, tokens, score=score)

    def commit(db, entity, saved):
        credit(db, entity, saved)
        if tokens.get(7):
            joined = store.membership(db, pid)[2]
            record = b2_guild_force._load(db, gid)
            amount = _earned(record, pid, joined) + tokens[7]
            record.setdefault('dkp_accum', {})[pid] = dict(joined=joined, amount=amount)
            b2_guild_force._save(db, gid, record)
    return commit


def skill_buildings(tw, record):
    """imp_guild_home_world:52,136,634. Only expose persisted hall instances.

    The shared B2 ledger belongs to one gid. Neither a guild's rank nor the
    static estate definition grants it a constructed building.
    """
    result = {}
    source = record.get('guild_home_world', {}).get('building_info', {})
    for no, group in source.items():
        row = tw.rows['guild_estate_unlock'].get(no)
        if not row or not row.get('unlock_skill'):
            continue
        instances = {}
        for key, value in group.get('buildings', {}).items():
            level, state = value.get('level', 1), value.get('state', 1)
            if (type(level) is int and 1 <= level <= row['build_level']
                    and type(state) is int and state in (1, 2, 3, 4)):
                instances[key] = dict(level=level, state=state)
        if instances:
            result[no] = {'buildings': instances}
    return result


def skill_context(db, tw, pid):
    from . import b2_guild_force
    member = store.membership(db, pid)
    if not member or not db.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='b2_guild_state'").fetchone():
        return member, {}
    return member, skill_buildings(tw, b2_guild_force._load(db, member[0]))


def syn_data(db, codec, tw, pid, online_ids, now):
    """__cc_gid__/__cc_guild__ for one viewer. Non-members get an empty guild."""
    member = store.membership(db, pid)
    if member is None:
        return {'__cc_guild__': {}}
    gid, title, _ = member
    record = store.guild(db, gid)
    members = store.members(db, gid)
    mem = {}
    for row in members:
        data = {'title': row['title'], 'hostnum': row['hostnum'], 'nickname': row['nickname'],
                'school': row['school'], 'level': row['level'], 'ts': row['joined_at'],
                'join_time': row['joined_at'], 'dkp_accum': 0, 'dkp_week': 0,
                'building_score_accum': 0, 'building_score_week': 0}
        if row['pid'] in online_ids:
            data['online'] = True
        mem[codec.wire(row['pid'])] = data
    requests = {}
    if permits(tw, title, 'deal_request'):
        requests = {codec.wire(r['pid']): {
            'time': r['created_at'], 'hostnum': r['hostnum'], 'nickname': r['nickname'],
            'school': r['school'], 'level': r['level'], 'number_id': ''}
            for r in store.applications(db, gid)}
    wire_gid = codec.wire(gid)
    # get_found, guild_get_token_by_type(1254) and get_guild_xiulian_score.
    found, prosperity, score = store.assets(db, gid)
    result = {'__cc_gid__': wire_gid, '__cc_guild__': {
        'gid': wire_gid, 'base': guild_base(codec, record, members, online_ids, found),
        'mem': mem, 'mem_data': {}, 'ts': now, 'player_req_info': requests,
        'auto_accept_flag': False, 'yanwu_level': 1, 'event': {},
        'misc': {'xiulian_score': score} if score else {},
        'guild_token': {1254: prosperity} if prosperity else {},
        'baoku': {}, 'bonus': {}}}
    from . import p11_guild_bandit_pve, p11_treasure_guild_war
    # Standalone guild tools can run against a pre-P11 database.
    tables = {r[0] for r in db.execute(
        "SELECT name FROM sqlite_master WHERE type='table' AND name IN ('guild_conflicts','p11_pve_open')")}
    if 'guild_conflicts' in tables:
        result['__cc_guild__'].update(p11_treasure_guild_war.guild_projection(db, codec, tw, gid, now))
    if 'p11_pve_open' in tables:
        p11_guild_bandit_pve.enrich_guild(db, codec, gid, result, now)
    from .p12_pvp_guild_gaps import enrich_guild
    enrich_guild(db, codec, tw, gid, result, now)
    from . import b2_guild_force
    b2_guild_force.enrich_guild(db, codec, tw, gid, result, now)
    if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='b2_guild_state'").fetchone():
        earned = b2_guild_force._load(db, gid)
        buildings = skill_buildings(tw, earned)
        if buildings:
            obj = result['__cc_guild__']
            obj['guild_home_world'] = {'building_info': buildings}
            obj['yanwu_level'] = max((entry['level'] for group in buildings.values()
                                      for entry in group['buildings'].values()
                                      if entry['state'] in (2, 3)), default=1)
        for row in members:
            mem[codec.wire(row['pid'])]['dkp_accum'] = _earned(earned, row['pid'], row['joined_at'])
    return result


async def viewer_data(world, pid):
    return await world.app.db.chat(syn_data, world.app.codec, world.tw, pid,
                                   set(online(world)), int(time.time()))


def update_membership(state, values):
    current = state[sync.ROOT]
    if 'gid' in values and values['gid'] != current.get('gid'):
        current['guild_sit'] = {'sit': []}
        from .cycled_tasks import GUILD_LOOP, abandon_task
        from .guild_tasks import FORCE_LOOPS
        for tid in (str(GUILD_LOOP), *FORCE_LOOPS):
            if tid in state.get('cycled_tasks_data', {}) and abandon_task(state, tid):
                tasks = state['tasks_data']
                tasks.pop(tid, None)
                if tasks.get('current_task_id') == tid:
                    del tasks['current_task_id']
    current.update(values)


async def sync_locked(world, player, *, mutate=None, extra_commit=None, values=None):
    """Commit the mirror under the player lock, atomically with extra_commit."""
    if values is None:
        values = await world.app.db.chat(mirror, world.app.codec, player.session.char.id)
    document = player.actor.properties
    current = (document.snapshot_root(sync.ROOT, View.STORE)
               if document.has_root(sync.ROOT) else {})
    if mutate is None and extra_commit is None \
            and all(current.get(k) == v for k, v in values.items()):
        return

    # guild_sit is transient and belongs to one membership only. A kick
    # followed by a new admission in the same window must release the old seat.
    changed_guild = 'gid' in values and current.get('gid') != values['gid']

    def apply(state):
        sync.initialize(state, world.tw)
        update_membership(state, values)
        if mutate is not None:
            mutate(state)
        return b'guild'

    receipt = await world.change_locked(player, uuid4().hex, apply, extra_commit=extra_commit)
    if changed_guild:
        from .guild_sit import hall
        hall(world).seats.pop(document.entity_id, None)
    await world.app.db.delivered(receipt)
    if (changed_guild and getattr(player, 'space_id', None)
            and player.actor.body.spaceno == world.tw.get('guild_sit_config', 588)['map_id']
            and present(world, player)):
        await world.visits.change(player, world.visits.home, reason='guild_changed')


async def refresh(world, player):
    """Rewrite one online character's guild fields from the database."""
    async with player.lock:
        if not present(world, player) or not ready(player):
            return False
        await sync_locked(world, player)
        async with movement_delivery(player.session):
            await world.flush_owner(player)
    return True


async def _send_locked(world, player, method, code, info):
    if not present(world, player):
        return
    async with movement_delivery(player.session):
        await world.flush_owner(player)
        await player.session.reply(method, code, method, info)


async def send(world, player, method, code, info):
    async with player.lock:
        await _send_locked(world, player, method, code, info)


async def reconcile(world, player):
    """Login hook for main control. Offline kicks and approvals arrive here."""
    if not ready(player):
        return
    async with guild_lock(world):
        await refresh(world, player)


async def broadcast(world, pids, method, info):
    """Refresh every online character in pids, then send the notify with their view."""
    players = online(world)
    for pid in pids:
        player = players.get(pid)
        if player is None or not await refresh(world, player):
            continue
        data = await viewer_data(world, pid)
        await send(world, player, method, OK, dict(info, **data))


async def refuse(world, player, method, code, info=None):
    await send(world, player, method, code, dict(info or {}))


async def force_count(session, name, args):
    world, player = actor(session)
    if player is None:
        return
    if not ready(player):
        gap(session, name, 'schema_not_integrated')
        return await refuse(world, player, name + '_back', PARA)
    if not force_ids(world.tw):
        gap(session, name, 'missing_table forces_info')
        return await refuse(world, player, name + '_back', PARA)
    counts = await world.app.db.chat(counts_for, world.tw, world.app.config.server_id)
    await send(world, player, name + '_back', OK, {'force_count': counts})


async def guild_list(session, name, args):
    world, player = actor(session)
    if player is None:
        return
    reason, force_id = args
    method = name + '_back'
    # The client reads info['__para__'] even on an error reply.
    info = {'__para__': {k: v for k, v in zip(('reason', 'force_id'), args) if type(v) is int}}
    if not ready(player):
        gap(session, name, 'schema_not_integrated')
        return await send(world, player, method, PARA, info)
    if type(reason) is not int or type(force_id) is not int or reason not in LIST_FIELDS \
            or force_id != ALL_FORCES and force_id not in force_ids(world.tw):
        gap(session, name, 'invalid_request')
        return await send(world, player, method, PARA, info)

    def read(db, codec, online_ids):
        result = {}
        for record in store.guilds(db, world.app.config.server_id,
                                   None if force_id == ALL_FORCES else force_id):
            data = guild_base(codec, record, store.members(db, record['gid']), online_ids,
                              store.assets(db, record['gid'])[0])
            wire = codec.wire(record['gid'])
            result[wire] = {'gid': wire, 'base': {k: data[k] for k in LIST_FIELDS[reason]
                                                  if k in data}}
            if reason == 4:
                from .p12_pvp_guild_gaps import relations
                result[wire]['alliance_enemy'] = relations(
                    db, codec, world.tw, record['gid'], int(time.time()), public=True)
        return result

    listing = await world.app.db.chat(read, world.app.codec, set(online(world)))
    await send(world, player, method, OK, dict(info, guild_list=listing))


async def create(session, name, args):
    """rpc_guild_create_guild(name=, intro=, force_id=, gold_num=)."""
    world, player = actor(session)
    if player is None:
        return
    method = name + '_back'
    title, intro, force_id, gold_num = text(args[0]), text(args[1]), args[2], args[3]
    async with guild_lock(world):
        if actor(session)[1] is not player:
            return
        if not ready(player):
            gap(session, name, 'schema_not_integrated')
            return await refuse(world, player, method, PARA)
        tw, config = world.tw, force_config(world.tw)
        if config is None:
            gap(session, name, 'missing_table force_const_config')
            return await refuse(world, player, method, PARA)
        if title is None or not valid_name(title):
            return await refuse(world, player, method, INVALID_NAME)
        if not intro or not intro.strip() or len(intro) > tw.get('guild_base', 1)['zongzhi_length']:
            return await refuse(world, player, method, INVALID_INTRO)
        if not force_ids(tw):
            gap(session, name, 'missing_table forces_info')
            return await refuse(world, player, method, PARA)
        if type(force_id) is not int or force_id not in force_ids(tw):
            return await refuse(world, player, method, FORCE_NOT_IN_TABLE)
        if base_of(player)['level'] < tw.get('gameplay_opening_rule', 3)['level']:
            return await refuse(world, player, method, CREATOR_LEVEL_LOW)
        pid, hostnum = session.char.id, world.app.config.server_id
        gid, now = new_id(), int(time.time())

        def check(db):
            if store.membership(db, pid) is not None:
                raise GuildError(ALREADY_IN_GUILD)
            if store.name_taken(db, hostnum, title):
                raise GuildError(NAME_TAKEN)
            counts = counts_for(db, tw, hostnum)
            if sum(counts.values()) >= tw.get('guild_base', 1)['max_guild_count']:
                raise GuildError(PARA)
            if force_full(force_id, counts, config):
                raise GuildError(FORCE_NUM_LIMIT)
            return (create_cost(tw, config, force_id, counts), store.next_seq(db, hostnum),
                    store.quit_at(db, pid))

        try:
            cost, seq, quit_time = await world.app.db.chat(check)
        except GuildError as error:
            return await refuse(world, player, method, error.code)
        if type(gold_num) is not int or gold_num != cost:
            # The client priced it from an older force count.
            return await refuse(world, player, method, NEED_REFRESH)

        codec = world.app.codec
        values = {'gid': codec.wire(gid), 'name': title, 'seq': seq, 'hostnum': hostnum,
                  'gid_force': force_id, 'gid_title': LEADER, 'gid_mem_list': [codec.wire(pid)],
                  'leader_id': codec.wire(pid), 'req_info': {}, 'guild_join_time': now,
                  'guild_quit_time': quit_time}
        record = dict(gid=gid, hostnum=hostnum, seq=seq, name=title, intro=intro,
                      gid_force=force_id, level=tw.get('guild_base', 1)['start_level'],
                      founder=pid, leader=pid, created_at=now)

        def debit(state):
            gold = state['base'].get('gold', 0)
            if gold < cost:
                raise GuildError(GOLD_NOT_ENOUGH)
            state['base']['gold'] = gold - cost

        def insert(db, entity, saved):
            if entity != pid or check(db) != (cost, seq, quit_time):
                raise GuildError(NEED_REFRESH)
            store.insert_guild(db, record)
            store.add_member(db, gid, pid, LEADER, now)
            store.clear_requests(db, pid)

        async with player.lock:
            if actor(session)[1] is not player:
                return
            if base_of(player).get('gold', 0) < cost:
                code = GOLD_NOT_ENOUGH
            else:
                try:
                    await sync_locked(world, player, mutate=debit, extra_commit=insert,
                                      values=values)
                    code = OK
                except GuildError as error:
                    code = error.code
                except sqlite3.IntegrityError:
                    code = NEED_REFRESH
        if code != OK:
            return await refuse(world, player, method, code)
        await send(world, player, method, OK, await viewer_data(world, pid))


async def quit_guild(session, name, args):
    world, player = actor(session)
    if player is None:
        return
    method = name + '_back'
    async with guild_lock(world):
        if actor(session)[1] is not player:
            return
        if not ready(player):
            gap(session, name, 'schema_not_integrated')
            return await refuse(world, player, method, PARA)
        pid, now = session.char.id, int(time.time())
        member = await world.app.db.chat(store.membership, pid)
        if member is None:
            await refresh(world, player)
            return await refuse(world, player, method, NO_GUILD_DATA, {'__cc_guild__': {}})
        gid, title, _ = member
        if title == LEADER:
            return await refuse(world, player, method, LEADER_CANNOT_QUIT)
        requests = await world.app.db.chat(store.requests_of, pid)
        values = {k: v for k, v in sync.blank().items() if k in MIRRORED}
        values.update(guild_quit_time=now,
                      req_info={world.app.codec.wire(g): t for g, t in requests.items()})
        if not all(has_base_field(player, k) for k in ('guild_dkp', 'freeze_guild_dkp')):
            gap(session, name, 'freeze_guild_dkp_not_integrated')
            return await refuse(world, player, method, PARA)

        def freeze(state):
            base = state['base']
            frozen = base.get('guild_dkp', 0) // 2
            if frozen > 0:
                base['guild_dkp'] -= frozen
                base['freeze_guild_dkp'] = base.get('freeze_guild_dkp', 0) + frozen

        def leave(db, entity, saved):
            if entity != pid or store.membership(db, pid) != member:
                raise GuildError(NEED_REFRESH)
            store.remove_member(db, pid)
            store.departed(db, pid, now)

        async with player.lock:
            if actor(session)[1] is not player:
                return
            try:
                await sync_locked(world, player, mutate=freeze, extra_commit=leave, values=values)
            except GuildError as error:
                return await _send_locked(world, player, method, error.code, {})
        await send(world, player, method, OK, {'__cc_guild__': {}})
        others = await world.app.db.chat(store.member_ids, gid)
        await broadcast(world, others, 'rpc_notify_guild_quit_back',
                        {'pid': world.app.codec.wire(pid)})


async def disband(session, name, args):
    world, player = actor(session)
    if player is None:
        return
    method = name + '_back'
    async with guild_lock(world):
        if actor(session)[1] is not player:
            return
        if not ready(player):
            gap(session, name, 'schema_not_integrated')
            return await refuse(world, player, method, PARA)
        pid = session.char.id

        def remove(db):
            member = store.membership(db, pid)
            if member is None:
                raise GuildError(NO_GUILD_DATA)
            if member[1] != LEADER:
                raise GuildError(NOT_LEADER)
            pids = store.member_ids(db, member[0])
            store.delete_guild(db, member[0])
            return pids

        try:
            pids = await transact(world, player, remove)
        except GuildError as error:
            return await refuse(world, player, method, error.code)
        await refresh(world, player)
        await send(world, player, method, OK, {'__cc_guild__': {}})
        # The assigned RPC list has no disband notify: others get properties only.
        players = online(world)
        for other in pids:
            if other != pid and other in players:
                await refresh(world, players[other])
