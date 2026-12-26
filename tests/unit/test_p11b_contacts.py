"""Registry, owner AOI and cold SQLite restart. TW 63.1.1.79, server-only draft."""
import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from hjyy.entities.avatar_members import imp_p11_contacts
from hjyy.services import chat, p11_contacts as api
from hjyy.storage import p11_contacts as store
from tests.unit.test_p8d_social import SocialCase, HOST, NOW


class Contacts(SocialCase):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        await self.db.chat(lambda db: db.executescript(store.SCHEMA))
        self.setup_world()

    def setup_world(self):
        self.world.friends_lock = asyncio.Lock()
        self.world.chat = chat.Chat(hostnum=HOST)
        self.world.chat.persistent = True

    def connect(self, char, document, spaceno):
        player = super().connect(char, document, spaceno)
        player.session.conn.send = AsyncMock()
        player.session.lab_console = None
        player.combat = SimpleNamespace(dead=False)
        return player

    async def restart(self, *players):
        result = await self.cold_start(*players)
        self.setup_world()
        return result

    async def snapshot(self, player):
        return await self.world.chat.restore(
            self.db, player.session.char.id, self.world.app.codec, clear=True)

    async def group(self, who, name, *args):
        events = await self.call(who, name, *args)
        return [a[0] for k, a in events if k == 'group_chat_do_event']

    async def create(self, who, name='霜石'):
        result = await self.group(who, 'group_chat_create_group', name, 0, 0, {}, 0)
        self.assertEqual((result[0]['event'], result[0]['errcode']), (13, 0))
        return result[0]['data']['group_id']

    async def join(self, owner, guest, gid):
        sent = await self.group(owner, 'group_chat_invite_someone', gid, self.wire(guest), HOST)
        self.assertEqual(sent[0]['event'], 17)
        self.assertIn(gid, (await self.snapshot(guest))['chat']['group_invite_info'])
        reply = await self.group(guest, 'group_chat_confirm_invite', gid, 1)
        self.assertEqual([e['event'] for e in reply], [14, 19])

    async def test_actual_signatures_and_voice_patch(self):
        self.assertEqual(len(imp_p11_contacts.ROUTES), 23)
        p = await self.player()
        route = 'rpc_chat_voice_switch'
        await self.call(p, route, {'world': 1, 'team': 1})
        await self.call(p, route, {'world': 0})
        await self.call(p, route, {'world': 1, 'bad_channel': 1})
        await self.call(p, route, {'world': 2})
        self.assertEqual(p.session.conn.send.await_count, 2)
        p, = await self.restart(p)
        state = (await self.snapshot(p))['chat']
        self.assertEqual(state['chat_voice_switch'], {'team': True, 'world': False})
        self.assertEqual(self.world.app.gaps.errors, [])

    async def test_special_follow_cooldown_private_fans_and_quiet(self):
        a, b, novice = await self.player(level=60), await self.player(level=63), await self.player(level=59)
        route = 'rpc_special_follow_follow_someone'
        args = (self.wire(b), HOST, 1, '伪造昵称')
        self.assertEqual((await self.call(novice, route, *args))[0][1][1], 1060111)
        await self.call(b, 'rpc_special_follow_set_do_not_disturb', 1)
        b.session.sent.clear()
        self.assertEqual((await self.call(a, route, *args))[0][1][:2], [1, 0])
        self.assertFalse(b.session.sent)
        self.assertEqual((await self.call(a, 'rpc_special_follow_set_remark',
                                          self.wire(b), '好友'))[0][1][:2], [4, 0])
        a, b = await self.restart(a, b)
        self.assertTrue((await self.snapshot(b))['spe_follow']['do_not_disturb'])
        self.assertIn(self.wire(a), (await self.snapshot(b))['spe_follow']['followers'])
        follow = (await self.snapshot(a))['spe_follow']['following'][self.wire(b)]
        self.assertEqual(follow['remark'], '好友')
        await self.call(a, 'rpc_special_follow_set_public_status', self.wire(b), HOST, 0, '')
        self.assertNotIn(self.wire(a), (await self.snapshot(b))['spe_follow']['followers'])
        with patch.object(api.time, 'time', return_value=NOW):
            await self.call(a, 'rpc_special_follow_cancel_follow', self.wire(b), HOST)
            self.assertEqual((await self.call(a, route, *args))[0][1][1], 1060052)
        with patch.object(api.time, 'time', return_value=NOW + 3600):
            self.assertEqual((await self.call(a, route, *args))[0][1][1], 0)
        await self.call(b, 'rpc_special_follow_forbid_follow_me', self.wire(a), HOST)
        self.assertFalse((await self.snapshot(a))['spe_follow']['following'])
        self.assertEqual((await self.call(a, route, *args))[0][1][1], 1060110)
        await self.call(b, 'rpc_special_follow_cancel_forbid_follow_me', self.wire(a), HOST)
        self.assertFalse((await self.snapshot(b))['spe_follow']['followers_blacklist'])

    async def test_pin_is_private_and_removed_with_friendship(self):
        a, b = await self.player(), await self.player()
        route = 'rpc_friend_set_top_id'
        self.assertEqual((await self.call(a, route, self.wire(b), HOST))[0][1][0]['errcode'], 7)
        pair = sorted((a.session.char.id, b.session.char.id))
        await self.db.chat(store.atomic, lambda db: db.execute('INSERT INTO friend_pairs VALUES(?,?)', pair))
        await self.call(a, route, self.wire(b), HOST)
        self.assertIn(self.wire(b), (await self.snapshot(a))['friends']['top_id_to_data'])
        self.assertFalse((await self.snapshot(b))['friends']['top_id_to_data'])
        await self.call(a, 'rpc_friend_remove_top_id', self.wire(b))
        self.assertFalse((await self.snapshot(a))['friends']['top_id_to_data'])
        await self.call(a, route, self.wire(b), HOST)
        await self.db.chat(store.atomic, lambda db: db.execute('DELETE FROM friend_pairs'))
        self.assertFalse((await self.snapshot(a))['friends']['top_id_to_data'])

    async def test_create_rollback_and_concurrent_replay(self):
        a = await self.player(silver=499)
        sent = await self.group(a, 'group_chat_create_group', '霜石', 0, 0, {}, 0)
        self.assertEqual(sent[0]['errcode'], 116405)
        self.assertEqual(self.base(a)['silver'], 499)
        b = await self.player(silver=4000)
        with patch.object(store, 'create', side_effect=store.Denied(116403)):
            await self.group(b, 'group_chat_create_group', '霜石', 0, 0, {}, 0)
        self.assertEqual(self.base(b)['silver'], 4000)
        self.assertFalse((await self.snapshot(b))['chat']['group_chat_info'])
        results = await asyncio.gather(*(self.call(b, 'group_chat_create_group', '霜石', 0, 0, {}, 0)
                                         for _ in range(2)))
        self.assertTrue(results)
        self.assertEqual(self.base(b)['silver'], 3500)
        await self.create(b, '云鲸')
        b, = await self.restart(b)
        self.assertEqual(self.base(b)['silver'], 1500)
        self.assertEqual(len((await self.snapshot(b))['chat']['group_chat_info']), 2)

    async def test_invite_expiry_and_membership_permissions(self):
        a, b, c = await self.player(silver=500), await self.player(), await self.player()
        gid = await self.create(a)
        with patch.object(api.time, 'time', return_value=NOW):
            await self.group(a, 'group_chat_invite_someone', gid, self.wire(b), HOST)
        with patch.object(api.time, 'time', return_value=NOW + store.INVITE_AGE):
            self.assertEqual((await self.group(b, 'group_chat_confirm_invite', gid, 1))[0]['errcode'], 116408)
            self.assertFalse((await self.snapshot(b))['chat']['group_invite_info'])
        self.assertEqual((await self.group(c, 'group_chat_get_group_info', gid))[0]['errcode'], 116398)
        self.assertEqual((await self.group(a, 'group_chat_leave_group', gid))[0]['errcode'], 116404)
        await self.join(a, b, gid)
        self.assertEqual((await self.group(b, 'group_chat_set_name', gid, '乙'))[0]['errcode'], 116396)
        await self.group(a, 'group_chat_set_name', gid, '归舟')
        await self.group(b, 'group_chat_set_member_extra', gid, {'alias': '乙'})
        await self.group(a, 'group_chat_transfer_group', gid, self.wire(b))
        a, b = await self.restart(a, b)
        info = (await self.snapshot(a))['chat']['group_chat_info'][gid]
        self.assertEqual((info['owner_id'], info['name']), (self.wire(b), '归舟'))
        self.assertEqual(info['members'][self.wire(b)]['extra']['alias'], '乙')
        await self.group(b, 'group_chat_kick_someone', gid, self.wire(a))
        self.assertNotIn(gid, (await self.snapshot(a))['chat']['group_chat_info'])
        dismissed = await self.group(b, 'chat_group_dismiss', gid)
        self.assertEqual(dismissed[0]['errcode'], 0)
        self.assertNotIn(gid, (await self.snapshot(b))['chat']['group_chat_info'])
        self.assertFalse(await self.db.chat(lambda db: db.execute(
            "SELECT 1 FROM p11_chat_members WHERE gid=?", (gid,)).fetchone()))

    async def test_group_send_history_unread_and_removed_access(self):
        a, b, c = await self.player(silver=500), await self.player(), await self.player()
        gid = await self.create(a)
        await self.join(a, b, gid)
        msg = dict(c=b'group', group_id=gid, msg='茶馆见', nickname='伪造', user_id=self.wire(b))
        self.assertEqual((await self.call(c, 'chat_send_message', msg))[0][1][0]['errcode'], 116398)
        await self.call(a, 'chat_send_message', msg)
        seen = [v[0] for n, v in b.session.sent if n == 'chat_rpc_receive_chat_message']
        self.assertEqual(len(seen), 1)
        self.assertEqual(seen[0]['user_id'], self.wire(a))
        self.assertEqual(self.text(seen[0]['nickname']), a.session.char.nickname)
        a, b = await self.restart(a, b)
        info = (await self.snapshot(b))['chat']['group_chat_info'][gid]
        self.assertEqual((info['last_read_msg_seq'], info['total_msg_seq']), (0, 1))
        history = await self.call(b, 'chat_get_personal_chat_history', gid, 0)
        self.assertEqual(self.text(history[0][1][0]['data']['c'][0]['msg']), '茶馆见')
        await self.call(b, 'group_chat_sync_last_read_seq', gid)
        self.assertEqual((await self.snapshot(b))['chat']['group_chat_info'][gid]['last_read_msg_seq'], 1)
        await self.group(b, 'group_chat_leave_group', gid)
        self.assertEqual((await self.group(b, 'group_chat_get_latest_history', gid))[0]['errcode'], 116398)
        await self.join(a, b, gid)
        recent = await self.group(b, 'group_chat_get_latest_history', gid)
        self.assertFalse(recent[0]['data']['chat_history'])

    async def test_death_timer_does_not_teleport_unpaired_characters(self):
        p = await self.player()
        p.combat.dead = True
        self.assertFalse(await self.call(p, 'rpc_jieyuan_enter_dead'))
        self.assertEqual(self.world.app.gaps.records[-1][-1], 'no_verified_jieyuan_pair')
