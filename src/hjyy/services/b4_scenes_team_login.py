"""TW 63.1.1.79. See M3_WAVE_B3_B4_SPEC. Local teams and account drafts only."""
from dataclasses import dataclass, field
import math
import time

from hjyy.protocol.prop_codec import encode
from hjyy.sync.schema import View
from .character import normalize_nickname
from .tables import TableError, position, positive


# spaces.s*/region, transportation_npc, interactPointStuff, trap. navipoint
# belongs to the client's pathfinder and is deliberately absent here.
_COLUMNS = {'region': 'region_id', 'transportation_npc': 'Trans_NPC_id',
            'interactPointStuff': 'serial_id', 'trap': 'serial_id'}


def _contains(points, xyz):
    """SERVER_DRAFT_POLICY: inclusive polygon in the map's x/z plane."""
    x, _, z = xyz
    inside = False
    x1, _, z1 = points[-1]
    for x2, _, z2 in points:
        cross = (x2 - x1) * (z - z1) - (x - x1) * (z2 - z1)
        if (cross == 0 and min(x1, x2) <= x <= max(x1, x2)
                and min(z1, z2) <= z <= max(z1, z2)):
            return True
        if (z1 > z) != (z2 > z) and (cross > 0) == (z2 > z1):
            inside = not inside
        x1, z1 = x2, z2
    return inside


class SceneLayers:
    """Mixin for SceneCatalog. Check the requested scene before every lookup."""

    def layers(self, scene):
        self._get('scene_info', scene, 'space_no')
        return {kind: len(self.tw.rows[name]) for kind in _COLUMNS
                if (name := f'spaces.s{scene}.{kind}') in self.tw.rows}

    def layer_point(self, scene, kind, serial):
        self._get('scene_info', scene, 'space_no')
        if kind not in _COLUMNS:
            raise TableError('scene_info', scene, reason='unknown_layer')
        table = f'spaces.s{scene}.{kind}'
        row = self._get(table, serial, _COLUMNS[kind])
        if kind == 'region':
            points = row.get('region_coordinate')
            if type(points) is not tuple or len(points) < 3 or not all(map(position, points)):
                raise TableError(table, serial, 'region_coordinate', 'invalid_polygon')
        elif not position(row.get('position')):
            raise TableError(table, serial, 'position', 'invalid_coordinates')
        return row

    def at_position(self, scene, kind, xyz):
        """Return active serials only. Missing activation radius never implies a catch-all."""
        if not position(xyz) or kind not in self.layers(scene):
            raise TableError('scene_info', scene, reason='invalid_boundary_query')
        result = []
        for serial in self.tw.rows[f'spaces.s{scene}.{kind}']:
            row = self.layer_point(scene, kind, serial)
            if kind == 'region':
                hit = _contains(row['region_coordinate'], xyz)
            elif row.get('is_loaded') != 1:
                continue
            elif kind == 'interactPointStuff':
                # Exact static anchor only. Do not treat create_detect_area as permission.
                hit = bool(row.get('No') and not row.get('no_need_create') and row['position'] == xyz)
            elif kind == 'transportation_npc':
                hit = (row.get('is_actived') == 1 and 'radius' in row
                       and math.dist(row['position'], xyz) <= row['radius'])
            else:
                x, y, z = row['position']
                hit = (math.hypot(xyz[0] - x, xyz[2] - z) <= row['radius']
                       and abs(xyz[1] - y) <= row['height'])
            if hit:
                result.append(serial)
        return tuple(sorted(result))


# login_service:883,888,899,932 and net/entities/account:168–194.
ACCOUNT = {'fetch_used_names': 0, 'get_chat_face_info': 0,
           'get_chat_nickname': 0, 'set_chat_nickname': 1}


def _set_nickname(db, account_id, server, nickname):
    # Use one SQLite statement to avoid overwriting a concurrent face upload.
    with db:
        db.execute('''INSERT INTO face_drafts(account_id,server_id,nickname,face_data)
                      VALUES (?,?,?,?) ON CONFLICT(account_id,server_id)
                      DO UPDATE SET nickname=excluded.nickname''',
                   (account_id, server, nickname, encode({}).SerializeToString()))


async def account(session, name, args):
    if session.state != 'CHARACTER_SELECT' or not session.account_id:
        return
    app = session.app
    identity = session.account_id, app.config.server_id
    if name == 'fetch_used_names':
        # SERVER_DRAFT_POLICY: limit the list to this authenticated account.
        chars = await app.db.characters(*identity)
        return await session.reply('fetch_used_names_back', True,
                                   [c.nickname for c in chars if not c.remove_ts])
    if name == 'set_chat_nickname':
        try:
            nick = normalize_nickname(args[0])
            if any(r['name'] in nick for r in app.world.tw.rows['name_block'].values()):
                raise ValueError('blocked nickname')
        except ValueError:
            # Same local failure convention as insert_chat_face_info.
            return await session.reply('set_chat_nickname_back', 1, '')
        await app.db.chat(_set_nickname, *identity, nick)
        return await session.reply('set_chat_nickname_back', 0, nick)
    draft = await app.db.face_draft(*identity)
    if name == 'get_chat_face_info':
        return await session.reply('get_chat_face_info_back', draft['face_data'])
    return await session.reply('get_chat_nickname_back', draft['nickname'])


# conduct_consts:5–45 maps these wire values to the keys of the conduct table.
# conduct_panel:244–253,379,382; avatar/conduct:19–36; conduct_service:52–137.
_COMMAND = dict(gather='jihe', strike='chuji', avoid='duobi', break_out='baofa',
                all_blood='jiaxue', focus_fire='jihuo', leave='yuanli', stop='tingshou',
                blood='danjia', follow='gensui')
EVENTS = dict(conduct_team='e_conduct_team', conduct_target='e_conduct_target',
              conduct_clean_target='e_clean_target', conduct_clean_all_targets='e_clean_all_targets')
OK, NOT_LEADER, COOLDOWN, FACTION, NO_ENTITY = range(1, 6)


def _reply(name, code, **data):
    return dict(event=EVENTS[name], errcode=code, data=data)


@dataclass
class Commands:
    marks: dict = field(default_factory=dict)
    team_time: int = 0
    target_time: int = 0

    def apply(self, world, player, name, args, now):
        from .combat import visible, valid_party
        if name == 'conduct_clean_all_targets':
            targets = list(self.marks)
            self.marks.clear()
            return _reply(name, OK, target_ids=targets)
        if name == 'conduct_clean_target':
            target, = args
            if type(target) is not bytes or not self.marks.pop(target, None):
                return _reply(name, NO_ENTITY)
            return _reply(name, OK, target=target)
        try:
            cmd = args[0].decode('ascii') if type(args[0]) is bytes else args[0]
        except UnicodeDecodeError:
            return _reply(name, NO_ENTITY)
        group = name == 'conduct_team'
        if (type(cmd) is not str or cmd not in _COMMAND
                or world.tw.get('conduct', _COMMAND[cmd])['type'] != (1 if group else 2)):
            return _reply(name, NO_ENTITY)
        if group:
            if self.team_time and now - self.team_time < 5:
                return _reply(name, COOLDOWN)
            self.team_time = now
            return _reply(name, OK, cmd=cmd)
        target = args[1]
        actor = visible(world, player, target)
        if actor is None or actor.guid in player.view.private_monsters:
            return _reply(name, NO_ENTITY)
        friend = cmd in ('blood', 'follow')
        if friend:
            if (actor is not player.actor
                    and world.teams.by_member.get(target) is not world.teams.by_member[player.session.entity.wire_id]):
                return _reply(name, FACTION)
        elif actor is player.actor or not valid_party(player, actor, {'target_party': (0,)}):
            return _reply(name, FACTION)
        if self.target_time and now - self.target_time < 1:
            return _reply(name, COOLDOWN)
        self.target_time = now
        self.marks[target] = cmd
        return _reply(name, OK, cmd=cmd, target=target)


def conduct(world, player, name, args):
    pid = player.session.entity.wire_id
    book = world.teams
    team = book.by_member.get(pid)
    if not team or team.leader != pid:
        return _reply(name, NOT_LEADER)
    result = team.commands.apply(world, player, name, args, int(time.time()))
    if result['errcode'] == OK:
        for uid in team.profiles:
            if uid != pid and book.active(uid):
                book.connections[uid].commands.append((team.tid, pid, result))
    return result


async def project_locked(world, player):
    """Recheck membership at delivery. Never acquire two player locks."""
    pid = player.session.entity.wire_id
    book = world.teams
    link = book.connections.get(pid)
    if link is None or link.player is not player or book.active(pid) is not player:
        return
    team = book.by_member.get(pid)
    commands = team.commands if team else Commands()
    projection = dict(team_time=commands.team_time, target_time=commands.target_time,
                      target_id=commands.marks.copy())
    if player.actor.properties.snapshot_root('conduct', View.OWNER) != projection:
        await world.p11_team.commit(player, lambda data: data.update(conduct=projection))
    while link.commands:
        tid, leader, event = link.commands.popleft()
        current = book.by_member.get(pid)
        if (current and (current.tid, current.leader) == (tid, leader)
                and book.active(pid) is player):
            await player.session.reply('conduct_do_event', event)


def watched(world, pid, number):
    # cutscene_manager:375–385. Do not infer viewing from a request to skip.
    team = world.teams.by_member.get(pid)
    return bool(positive(number) and team and team.profiles and all(
        (member := world.teams.active(uid)) and number in member.watched_movies
        for uid in team.profiles))


def set_like(data, task, like):
    # team_all_server_handler:16–24 passes the team_task number, not a player ID.
    likes = data['team_tag']['like_list']
    if like and task not in likes:
        likes.append(task)
    if not like and task in likes:
        likes.remove(task)


def quit_waiting(data, tw):
    # SERVER_DRAFT_POLICY: only remove server-enrolled waiting scenes and
    # corresponding queue timestamps. Never drop an unrelated match.
    match = data['match']
    waiting = match.get('match_waiting_scene', {})
    for scene in tuple(waiting):
        row = tw.get('waiting_match_param', scene)
        if row['wait_matching_scene'] != scene:
            raise TableError('waiting_match_param', scene, 'wait_matching_scene')
        del waiting[scene]
        # Waiting scene 12102 belongs to gameplay 103, not match 103.
        for key in tuple(match['match_dict']):
            if tw.rows['match_param'].get(key, {}).get('gameplay_id') == row['gameplay_id']:
                del match['match_dict'][key]
