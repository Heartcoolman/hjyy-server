"""TW school_change_service:35–125, school_letter_panel:111–131,157–163.
One live school task owns the letter. Reposting refreshes its time, never
its signatures. Only an authenticated schoolmate may add an agreement.
"""
import asyncio
from contextlib import AsyncExitStack
import time
from uuid import uuid4

from hjyy.sync.scletter import ROOT
from . import b2_pvp_social, chapter, chapter_rules as rules, chat, p10_scene, p9_zongpai
from .chat_gateway import DELIVERY_TIMEOUT
from .movement import movement_delivery

# school_letter_consts:5–23, like_post_consts.ACTION_AGREE
OK, CHAT_ERROR, BAD_POST, BAD_ACTION, SELF = 0, 1, 11502, 3, 11501
AGREE = 1
GAME = rules.PLAY_EVENTS['E_TASK_AGREE']


def _task(tw, tasks, school):
    for tid, item in chapter.instances(tasks):
        row = tw.rows['tasks'].get(item['No'], {})
        if (row.get('task_play_finish') == (GAME,) and row.get('school_no') == (school,)
                and item.get('state') == chapter.DOING and item.get('ID') == tid
                and p9_zongpai.is_task(tw, row['no'])):
            setting, = row['task_play_finish_param']
            cfg = tw.get('scletter_setting', setting)
            if rules.play_quota(row) == cfg['agree_limit']:
                return tid, row, cfg


def reconcile(state, tw):
    """Discard obsolete or unverified legacy scalar credit before validation."""
    tasks = state[chapter.TASKS]
    active = _task(tw, tasks, state['base'].get('school'))
    ledger = state.get(ROOT)
    if ledger and ledger.get('tid') and (not active or ledger['tid'] != active[0]):
        # TW supports removing bag entries, not deleting a published root.
        state[ROOT] = {'posts': {}}
        ledger = None
    if active:
        tid = active[0]
        item = tasks[tid]
        post = next(iter(ledger['posts'].values()), {}) if ledger and ledger.get('tid') == tid else {}
        count = sum(reply.get('pid') == pid and reply.get('to_id') == post.get('ID')
                    and pid != post.get('ID') and reply.get('action') == AGREE
                    for pid, reply in post.get('replies', {}).items())
        if count:
            item[rules.GAMEPLAY] = count
        else:
            item.pop(rules.GAMEPLAY, None)


async def _broadcast(world, sender, result, message):
    for peer in result.recipients:
        player = world.players.get(peer.guid)
        if not player:
            continue
        try:
            async with asyncio.timeout(DELIVERY_TIMEOUT), player.lock:
                if (not p10_scene.active(world, sender) or not p10_scene.active(world, player)
                        or sender.actor.body.school != result.message.sender.school
                        or player.actor.body.school != result.message.sender.school):
                    continue
                data = world.chat.payload(chat.roster(world), result, peer, world.app.codec)
                if data:
                    data.update(school_letter=True, letter_msg=message)
                    await player.session.reply('chat_rpc_receive_chat_message', data)
        except (OSError, EOFError):
            world.app.counters['chat_delivery_failed'] += 1


async def request(session, name, args):
    world = session.app.world
    author = p10_scene.by_id(world, args[0])
    caller = world.players.get(session.entity.guid)
    if not caller or caller.session is not session:
        return
    if not author:
        return await session.reply(name, BAD_POST, [])
    async with AsyncExitStack() as stack:
        for player in sorted({p.actor.guid: p for p in (author, caller)}.values(),
                             key=lambda p: p.actor.guid):
            await stack.enter_async_context(player.lock)
        if (not all(p10_scene.active(world, p) for p in (author, caller))
                or caller.actor.body.school != author.actor.body.school):
            return await session.reply(name, BAD_POST, [])
        active = _task(world.tw, p10_scene.root(author, chapter.TASKS), author.actor.body.school)
        if not active:
            return await session.reply(name, BAD_POST, [])
        tid, row, cfg = active
        now = int(time.time())
        owner, signer = p10_scene.eid(author), p10_scene.eid(caller)
        post = p10_scene.root(author, ROOT).get('posts', {}).get(owner)
        announcement = None
        if name == 'rpc_scletter_post':
            data = args[1]
            if (author is not caller or type(data) is not dict
                    or data.get('entity_id', owner) != owner
                    or data.get('school_id', author.actor.body.school) != author.actor.body.school):
                return await session.reply(name, BAD_POST, [])
            message = chat._text(data.get('letter_msg'))
            if (message is None or len(message) > world.chat.limits[0]
                    or (message and not message.isprintable()) or b2_pvp_social.muted(caller, now)
                    or post and now < post['ts'] + cfg['cooling_time']):
                return await session.reply(name, CHAT_ERROR, [])
            peers = chat.roster(world)
            schoolmates = {key for key, p in peers.items() if p.profile.school == caller.actor.body.school}
            announcement = world.chat.send(peers, session.session_id, 'school',
                                           data.get('msg') or cfg['talk_text'], members=schoolmates)
            if announcement.status != 'ok':
                return await session.reply(name, CHAT_ERROR, [])
            post = dict(ID=owner, No=cfg['id'], ts=now, ts_expire=now + cfg['expire_time'],
                        reply_max=cfg['agree_limit'], replies=post['replies'] if post else {})
        elif not post or now >= post['ts_expire']:
            return await session.reply(name, BAD_POST, [])
        elif name == 'rpc_scletter_refresh':
            return await session.reply(name, OK, [post])
        elif caller is author:
            return await session.reply(name, SELF, [])
        elif type(args[1]) is not int or args[1] != AGREE:
            return await session.reply(name, BAD_ACTION, [])
        elif signer in post['replies']:
            return await session.reply(name, OK, [post])
        elif len(post['replies']) >= cfg['agree_limit']:
            return await session.reply(name, cfg['agree_limit_text'], [post])
        else:
            post['replies'][signer] = dict(to_id=owner, pid=signer,
                                           pnickname=session.char.nickname, action=AGREE)

        def update(state):
            state[ROOT] = dict(tid=tid, posts={owner: post})
            return b'scletter'

        receipt = await world.change_locked(author, 'scletter.' + uuid4().hex, update)
        if announcement:
            async with movement_delivery(session):
                await world.flush_owner(author)
            await world.app.db.delivered(receipt)
        else:
            await chapter.notify_locked(world, author, receipt, tid, row['no'], chapter.MODIFY,
                                        keys=(rules.GAMEPLAY,))
        await session.reply(name, OK, [post])
    if announcement:
        await _broadcast(world, author, announcement, message)
