"""Join, approve, invite, kick and assign titles. server-only draft.

Client (guild_member_handler / common_pop_player_info):
* join(guild_id_list=[gid]); reply_request(pid, op) with
  GUILD_APPLY_JOIN_OP_YES 1 / NO 2; invite_member(pid); kick(kick_pid);
  assign_title(assign_pid, assign_title); response_invite_join(gid, pid).
* is_guild_client_set_title_valid excludes LEADER 1, FORMAL 100 and APPRET 200.
  Demotion and leader transfer are other RPCs outside this branch.
* guild_op_permission: deal_request, fire_member, assign_title, priority,
  male_female. Gender is consts.BODY_TYPE_GENDER[body_type] (misc.py:3082);
  matching it to male_female is inference.

Gaps kept:
* Delivering an invite uses rpc_guild_invite_coming_back, not assigned here.
  The invite is stored; response_invite_join accepts it.
* The invite button is shown to every member and no server rule is proven.
  Only deal_request titles may invite, so invites cannot bypass approval.
* text_msg[116072] lets a founder be kicked after 35 days offline. Offline
  duration is not tracked, so founders are never kicked.
* auto_accept_flag has no assigned setter and stays off.
"""
import time

from hjyy.services import guild as core
from hjyy.services.chat_contract import BODY_TYPE_GENDER
from hjyy.storage import guild as store

YES, NO = 1, 2


def _title_for(tw, level):
    """get_mem_title_by_mem_level."""
    limit = tw.get('guild_base', 1)['apprentice_level_max']
    return core.APPRET if level < limit else core.FORMAL


def _member(db, pid):
    member = store.membership(db, pid)
    if member is None:
        raise core.GuildError(core.NO_GUILD_DATA)
    return member


def _officer(db, tw, pid, operation):
    gid, title, _ = _member(db, pid)
    if not core.permits(tw, title, operation):
        raise core.GuildError(core.PERMISSION_DENIED)
    return gid, title


def _join_level(tw):
    return tw.get('gameplay_opening_rule', 3)['level']


def _admit(db, tw, gid, pid, now):
    """Insert one member after level, single-guild, host and capacity checks."""
    record, person = store.guild(db, gid), store.profile(db, pid)
    if record is None or person is None:
        raise core.GuildError(core.NO_SUCH_GUILD)
    if store.membership(db, pid) is not None:
        raise core.GuildError(core.ALREADY_IN_OTHER_GUILD)
    if person['hostnum'] != record['hostnum']:
        raise core.GuildError(core.INVITE_OTHER_HOST)
    if person['level'] < _join_level(tw):
        raise core.GuildError(core.JOINER_LEVEL_LOW)
    title = _title_for(tw, person['level'])
    code = core.full_code(db, tw, record, title)
    if code is not None:
        raise core.GuildError(code)
    store.add_member(db, gid, pid, title, now)
    store.clear_requests(db, pid)


async def _start(session, name):
    """Common entry: (world, player, back method) or None after replying."""
    world, player = core.actor(session)
    if player is None:
        return None
    method = name + '_back'
    if not core.ready(player):
        core.gap(session, name, 'schema_not_integrated')
        await core.refuse(world, player, method, core.PARA)
        return None
    return world, player, method


async def join(session, name, args):
    started = await _start(session, name)
    if started is None:
        return
    world, player, method = started
    wanted = args[0]
    if type(wanted) not in (list, tuple) or not 0 < len(wanted) <= core.MAX_PLAYER_REQUESTS:
        core.gap(session, name, 'invalid_request')
        return await core.refuse(world, player, method, core.PARA)
    gids = list(dict.fromkeys(core.parse_id(world, v) for v in wanted))
    if None in gids:
        return await core.refuse(world, player, method, core.PARA)
    async with core.guild_lock(world):
        if core.actor(session)[1] is not player:
            return
        pid, hostnum, now = session.char.id, world.app.config.server_id, int(time.time())

        def apply_to(db, tw):
            if store.membership(db, pid) is not None:
                raise core.GuildError(core.ALREADY_IN_GUILD)
            person = store.profile(db, pid)
            if person is None or person['level'] < _join_level(tw):
                raise core.GuildError(core.JOINER_LEVEL_LOW)
            pending = store.requests_of(db, pid)
            added, code = [], core.NO_SUCH_GUILD
            for gid in gids:
                record = store.guild(db, gid)
                if record is None or record['hostnum'] != hostnum:
                    continue
                if gid in pending:
                    code = core.ALREADY_APPLIED
                    continue
                if len(pending) + len(added) >= core.MAX_PLAYER_REQUESTS:
                    break
                store.add_application(db, gid, pid, now, core.MAX_REQUESTS)
                added.append(gid)
            if not added:
                raise core.GuildError(code)

        try:
            await core.transact(world, player, apply_to, world.tw)
        except core.GuildError as error:
            return await core.refuse(world, player, method, error.code)
        await core.refresh(world, player)
        await core.send(world, player, method, core.OK, {})


async def reply_request(session, name, args):
    started = await _start(session, name)
    if started is None:
        return
    world, player, method = started
    target, op = core.parse_id(world, args[0]), args[1]
    if target is None or type(op) is not int or op not in (YES, NO):
        core.gap(session, name, 'invalid_request')
        return await core.refuse(world, player, method, core.PARA)
    wire = world.app.codec.wire(target)
    async with core.guild_lock(world):
        if core.actor(session)[1] is not player:
            return
        pid, now = session.char.id, int(time.time())

        def decide(db, tw):
            gid, _ = _officer(db, tw, pid, 'deal_request')
            if not store.applied(db, gid, target):
                raise core.GuildError(core.REQUEST_HANDLED)
            if op == YES:
                _admit(db, tw, gid, target, now)
            else:
                store.remove_application(db, gid, target)
            return gid

        try:
            gid = await core.transact(world, player, decide, world.tw)
        except core.GuildError as error:
            return await core.refuse(world, player, method, error.code, {'pid': wire})
        await core.refresh(world, player)
        await core.send(world, player, method, core.OK,
                        dict({'pid': wire}, **await core.viewer_data(world, pid)))
        applicant = core.online(world).get(target)
        if applicant is not None:
            await core.refresh(world, applicant)
        if op == YES:
            members = await world.app.db.chat(store.member_ids, gid)
            await core.broadcast(world, [m for m in members if m != pid],
                                 'rpc_notify_guild_join_back', {'pid': wire})


async def invite_member(session, name, args):
    started = await _start(session, name)
    if started is None:
        return
    world, player, method = started
    target = core.parse_id(world, args[0])
    if target is None or target == session.char.id:
        core.gap(session, name, 'invalid_request')
        return await core.refuse(world, player, method, core.PARA)
    async with core.guild_lock(world):
        if core.actor(session)[1] is not player:
            return
        pid, now = session.char.id, int(time.time())

        def record_invite(db, tw):
            gid, _ = _officer(db, tw, pid, 'deal_request')
            person, record = store.profile(db, target), store.guild(db, gid)
            if person is None:
                raise core.GuildError(core.PARA)
            if person['hostnum'] != record['hostnum']:
                raise core.GuildError(core.INVITE_OTHER_HOST)
            if store.membership(db, target) is not None:
                raise core.GuildError(core.HAS_GUILD_CANNOT_INVITE)
            if person['level'] < _join_level(tw):
                raise core.GuildError(core.INVITEE_LEVEL_LOW)
            store.add_invite(db, gid, target, pid, now)

        try:
            await core.transact(world, player, record_invite, world.tw)
        except core.GuildError as error:
            return await core.refuse(world, player, method, error.code)
        core.gap(session, name, 'invite_coming_delivery_not_assigned')
        await core.send(world, player, method, core.OK, {})


async def response_invite_join(session, name, args):
    started = await _start(session, name)
    if started is None:
        return
    world, player, method = started
    # team/team_confirm.py MessageData.on_ok forwards info.gid and info.pid.
    # An older prompt cannot accept a different officer's invitation.
    gid, sender = (core.parse_id(world, value) for value in args)
    if gid is None or sender is None:
        core.gap(session, name, 'invalid_request')
        return await core.refuse(world, player, method, core.PARA)
    async with core.guild_lock(world):
        if core.actor(session)[1] is not player:
            return
        pid, now = session.char.id, int(time.time())

        def accept(db, tw):
            inviter = store.take_invite(db, gid, pid)
            if inviter is None or inviter != sender:
                raise core.GuildError(core.REQUEST_HANDLED)
            member = store.membership(db, inviter)
            if member is None or member[0] != gid \
                    or not core.permits(tw, member[1], 'deal_request'):
                raise core.GuildError(core.PERMISSION_DENIED)
            _admit(db, tw, gid, pid, now)

        try:
            await core.transact(world, player, accept, world.tw)
        except core.GuildError as error:
            return await core.refuse(world, player, method, error.code)
        await core.refresh(world, player)
        await core.send(world, player, method, core.OK, await core.viewer_data(world, pid))
        members = await world.app.db.chat(store.member_ids, gid)
        await core.broadcast(world, [m for m in members if m != pid],
                             'rpc_notify_guild_join_back',
                             {'pid': world.app.codec.wire(pid)})


async def kick(session, name, args):
    started = await _start(session, name)
    if started is None:
        return
    world, player, method = started
    target = core.parse_id(world, args[0])
    if target is None or target == session.char.id:
        core.gap(session, name, 'invalid_request')
        return await core.refuse(world, player, method, core.PARA)
    wire = world.app.codec.wire(target)
    async with core.guild_lock(world):
        if core.actor(session)[1] is not player:
            return
        pid, now = session.char.id, int(time.time())

        def remove(db, tw):
            gid, title = _officer(db, tw, pid, 'fire_member')
            member = store.membership(db, target)
            if member is None or member[0] != gid:
                raise core.GuildError(core.MEM_NOT_IN_GUILD)
            if store.guild(db, gid)['founder'] == target:
                raise core.GuildError(core.CANNOT_KICK_FOUNDER)
            if core.priority(tw, member[1]) <= core.priority(tw, title):
                raise core.GuildError(core.PERMISSION_DENIED)
            store.remove_member(db, target)
            store.departed(db, target, now)
            return gid

        try:
            gid = await core.transact(world, player, remove, world.tw)
        except core.GuildError as error:
            return await core.refuse(world, player, method, error.code, {'pid': wire})
        await core.refresh(world, player)
        await core.send(world, player, method, core.OK,
                        dict({'pid': wire}, **await core.viewer_data(world, pid)))
        members = await world.app.db.chat(store.member_ids, gid)
        await core.broadcast(world, [target, *(m for m in members if m != pid)],
                             'rpc_notify_guild_kick_back', {'pid': wire})


async def assign_title(session, name, args):
    started = await _start(session, name)
    if started is None:
        return
    world, player, method = started
    target, title = core.parse_id(world, args[0]), args[1]
    permissions = world.tw.rows.get('guild_op_permission', {})
    if target is None or type(title) is not int or title not in permissions \
            or title in (core.LEADER, core.FORMAL, core.APPRET):
        core.gap(session, name, 'invalid_request')
        return await core.refuse(world, player, method, core.PARA)
    async with core.guild_lock(world):
        if core.actor(session)[1] is not player:
            return
        pid = session.char.id
        if target == pid:
            return await core.refuse(world, player, method, core.TITLE_SELF)
        gender = permissions[title].get('male_female')

        def promote(db, tw):
            gid, own = _officer(db, tw, pid, 'assign_title')
            member = store.membership(db, target)
            if member is None or member[0] != gid:
                raise core.GuildError(core.MEM_NOT_IN_GUILD)
            current = member[1]
            if current == core.APPRET:
                raise core.GuildError(core.TITLE_APPRET)
            if core.priority(tw, current) <= core.priority(tw, own):
                raise core.GuildError(core.PERMISSION_DENIED)
            if core.priority(tw, title) < core.priority(tw, own):
                raise core.GuildError(core.TITLE_ABOVE_SELF)
            if current == title:
                raise core.GuildError(core.TITLE_SAME)
            if gender is not None:
                # avatars.body_type indexes BODY_TYPE_GENDER.
                body = db.execute('SELECT body_type FROM avatars WHERE id=?',
                                  (target,)).fetchone()[0]
                if not 0 <= body < len(BODY_TYPE_GENDER) or BODY_TYPE_GENDER[body] != gender:
                    raise core.GuildError(core.PARA)
            level = store.guild(db, gid)['level']
            if store.title_count(db, gid, title) >= core.title_limit(tw, level, title):
                raise core.GuildError(core.TITLE_FULL)
            store.set_title(db, target, title)

        try:
            await core.transact(world, player, promote, world.tw)
        except core.GuildError as error:
            return await core.refuse(world, player, method, error.code)
        await core.refresh(world, player)
        await core.send(world, player, method, core.OK, await core.viewer_data(world, pid))
        # assign_title notify RPCs are not assigned here: the target gets properties.
        other = core.online(world).get(target)
        if other is not None:
            await core.refresh(world, other)
