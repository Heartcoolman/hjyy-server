"""Synthetic chat requests and four server-owned character snapshots."""
from dataclasses import replace
import unittest

from hjyy.protocol.entity_id import IdCodec
from hjyy.protocol.prop_codec import decode_args, encode_args
from hjyy.services.chat import Chat, Peer, Profile


def peer(n, position, instance=b'first'):
    profile = Profile(bytes([n]) * 12, f'棋手{n}', 10 + n, n, n + 1)
    return Peer(profile, f'connection-{n}', 10 + n, 1, instance, position)


class ChatTests(unittest.TestCase):
    def setUp(self):
        self.chat, self.codec = Chat(), IdCodec()
        self.a, self.b = peer(1, (0, 0, 0)), peer(2, (1, 2, 3))
        self.c, self.d = peer(3, (41, 0, 0)), peer(4, (0, 0, 0), b'second')
        self.peers = {p.pid: p for p in (self.a, self.b, self.c, self.d)}

    def submit(self, data, **kwargs):
        return self.chat.submit(self.peers, self.a.session_id, data, self.codec, **kwargs)

    def send(self, sender, target, text='落子', **kwargs):
        return self.chat.send(self.peers, sender.session_id, 'personal', text,
                              target=target.pid, **kwargs)

    def rejected(self, result, status):
        self.assertEqual(result.status, status)
        self.assertIsNone(result.message)
        self.assertEqual(result.recipients, ())
        self.assertIsNone(self.chat.payload(self.peers, result, self.a, self.codec))

    def test_world_rebuilds_profile_from_current_session_and_keeps_commands_inert(self):
        incoming = dict(c='world', channel='world', msg='@tp side', msg_type=1071,
                        entity_id=self.b.pid, user_id=self.b.pid, nickname='冒名', system=1,
                        school_id=9, body_type=9, level=99, axis=[12, 1, 2], uid=7, ID=42,
                        __serial_data=['冒名'], __pack_chat_msg_dict__={'a': 1})
        [request], _ = decode_args(encode_args([incoming]))
        result = self.submit(request)
        self.assertEqual(result.status, 'ok')
        self.assertCountEqual(result.recipients, self.peers.values())
        self.assertNotIn('@tp side', repr(result))
        self.assertNotIn(self.a.session_id, repr(result))
        for recipient in result.recipients:
            data = self.chat.payload(self.peers, result, recipient, self.codec)
            self.assertEqual(data, dict(c='world', channel='world', msg='@tp side',
                                        entity_id=self.a.pid, user_id=self.a.pid,
                                        nickname='棋手1', school_id=1, body_type=2, level=11,
                                        sent_by_player=1, msg_type=1071,
                                        system=0))
            data['nickname'] = '只改一份'
        self.assertEqual(self.submit(request).status, 'ok')  # Local display ID is not a retry key.

    def test_space_uses_server_position_and_instance_even_outside_avatar_visibility(self):
        for distance in (39, 40, 41):
            self.peers[self.c.pid] = replace(self.c, position=(distance, 0, 0))
            result = self.submit(dict(channel=b'space', msg='围观', axis=[41, 0, 0]))
            expected = [self.a.pid, self.b.pid] + ([self.c.pid] if distance <= 40 else [])
            self.assertCountEqual([p.pid for p in result.recipients], expected)
            data = self.chat.payload(self.peers, result, self.b, self.codec)
            self.assertEqual(data['axis'], [0, 0, 0])
        for point in (None, (0, 0), (float('nan'), 0, 0), (0, 41, 0), (30, 0, 30)):
            self.peers[self.b.pid] = replace(self.b, position=point)
            self.assertEqual(self.submit(dict(c='space', msg='围观')).recipients, (self.a,))
        self.peers[self.a.pid] = replace(self.a, position=None)
        self.rejected(self.submit(dict(c='space', msg='围观')), 'missing_position')
        self.assertEqual(len(self.submit(dict(c='world', msg='开局')).recipients), 4)

    def test_private_both_directions_and_only_named_participants(self):
        for self.codec in (IdCodec(), IdCodec('base64')):
            for sender, target in ((self.a, self.d), (self.d, self.a)):
                for target_id in (self.codec.text(target.pid), self.codec.wire(target.pid)):
                    data = dict(c='personal', to_pid=target_id, msg='对弈',
                                to_name='错误昵称')
                    result = self.chat.submit(self.peers, sender.session_id, data, self.codec)
                    self.assertEqual(result.recipients, (sender, target))
                    for p in self.peers.values():
                        msg = self.chat.payload(self.peers, result, p, self.codec)
                        if p not in (sender, target):
                            self.assertIsNone(msg)
                            continue
                        self.assertEqual(msg['unread'], int(p == target))
                        self.assertEqual(msg['entity_id'], self.codec.wire(sender.pid))
                        self.assertEqual(msg['user_id'], self.codec.wire(sender.pid))
                        self.assertEqual(msg['to_pid'], self.codec.wire(target.pid))
                        self.assertEqual(msg['to_name'], target.profile.nickname)
                        self.assertNotIn('axis', msg)
        self.assertEqual(self.chat.history(self.peers, self.b.session_id, self.d.pid), ())

    def test_block_mute_offline_unknown_and_self_have_no_success_echo(self):
        a, b = self.a, self.b
        self.chat.block(self.peers, b.session_id, a.pid)
        self.rejected(self.send(a, b), 'blocked')
        self.rejected(self.send(b, a), 'blocked')
        for channel in ('world', 'space'):
            self.assertNotIn(b, self.submit(dict(c=channel, msg='观战')).recipients)
        self.chat.block(self.peers, b.session_id, a.pid, False)
        self.chat.mute(a.pid)
        self.rejected(self.submit(dict(c='world', msg='问好')), 'muted')
        self.rejected(self.send(a, b), 'muted')
        self.chat.mute(a.pid, False)
        self.rejected(self.send(a, a), 'invalid_target')
        self.rejected(self.send(a, peer(5, None)), 'unknown_target')
        del self.peers[b.pid]
        self.rejected(self.send(a, b), 'offline')
        self.rejected(self.send(b, a), 'not_online')
        self.assertEqual(self.chat.history(self.peers, a.session_id, b.pid), ())
        self.assertEqual(self.chat.unread(self.peers, a.session_id, b.pid), 0)

    def test_bad_targets_and_channels_never_fall_back_to_broadcast_or_private(self):
        for key in ('c', 'channel'):
            for value in (None, 0, 3, 4, b'\xff', 'hostnum_world', ['world']):
                self.rejected(self.submit({key: value, 'msg': '请指教'}), 'invalid_channel')
        request = dict(c='personal', channel='world', msg='棋')
        self.rejected(self.submit(request), 'invalid_channel')
        self.rejected(self.submit(dict(c='personal', msg='棋')), 'invalid_target')
        for target in (None, self.a.pid, self.b.guid, '坏编号', b'\xff', {}):
            request = dict(c='personal', to_pid=target, msg='棋')
            self.rejected(self.submit(request), 'invalid_target')
        self.rejected(self.submit(dict(c='world', to_pid=self.b.pid, msg='棋')), 'invalid_target')
        for kind in (1, 1071.0, '1071'):
            self.rejected(self.submit(dict(c='world', msg_type=kind, msg='棋')),
                          'unsupported_content')
        self.rejected(self.submit(['space', '棋']), 'invalid_request')

    def test_text_limit_counts_unicode_and_rejects_invalid_input_without_logging(self):
        for value in (None, [], '', '   ', '\ud800', b'\xff', '棋\n盘', '棋\x00盘'):
            self.rejected(self.submit(dict(c='world', msg=value)), 'invalid_text')
        text = '黑' * 98 + '🟡'
        self.assertEqual(self.submit(dict(c='world', msg=text.encode())).message.text, text)
        self.rejected(self.send(self.a, self.b, text + '子'), 'too_long')
        self.assertEqual(self.chat.history(self.peers, self.a.session_id, self.b.pid), ())

    def test_stale_recipient_rechecked_after_block_movement_and_identity_change(self):
        a, b = self.a, self.b
        nearby = self.submit(dict(c='space', msg='轮到你'))
        private = self.send(a, b)
        for changes in (dict(session_id='rejoined'), dict(guid=88), dict(epoch=2),
                        dict(profile=self.c.profile)):
            self.peers[b.pid] = replace(b, **changes)
            self.assertIsNone(self.chat.payload(self.peers, private, b, self.codec))
        self.peers[b.pid] = replace(b, position=(42, 0, 0))
        self.assertIsNone(self.chat.payload(self.peers, nearby, b, self.codec))
        self.peers[b.pid] = replace(b, instance=b'elsewhere')
        self.assertIsNone(self.chat.payload(self.peers, nearby, b, self.codec))
        self.peers[b.pid] = b
        self.chat.block(self.peers, b.session_id, a.pid)
        self.assertIsNone(self.chat.payload(self.peers, private, b, self.codec))

    def test_retry_key_survives_relogin_and_does_not_hide_new_messages(self):
        a, b = self.a, self.b
        self.assertEqual(self.send(a, b, request_id=0).status, 'ok')
        self.rejected(self.send(a, b, request_id=0), 'duplicate')
        self.assertEqual(self.send(b, a, request_id=0).status, 'ok')
        new = replace(a, session_id='new', guid=81, epoch=9)
        self.peers[a.pid] = new
        self.rejected(self.send(a, b), 'not_online')
        self.rejected(self.send(new, b, request_id=0), 'duplicate')
        self.assertEqual(self.send(new, b, request_id=1).recipients, (new, b))
        self.assertEqual(self.chat.unread(self.peers, b.session_id, new.pid), 2)
        self.assertEqual(len(self.chat.history(self.peers, new.session_id, b.pid)), 3)
        with self.assertRaisesRegex(ValueError, 'not_online'):
            self.chat.history(self.peers, a.session_id, b.pid)
        for key in (-1, True, '', [], 'x' * 65):
            self.rejected(self.send(new, b, request_id=key), 'invalid_request')

    def test_new_character_reusing_guid_cannot_inherit_chat_or_screening_rules(self):
        a, b = self.a, self.b
        self.chat.remember(b.pid)
        original = self.send(a, b)
        self.chat.block(self.peers, b.session_id, a.pid)
        self.chat.mute(b.pid)
        del self.peers[b.pid]
        guest = replace(peer(5, (0, 0, 0)), guid=b.guid)
        self.peers[guest.pid] = guest
        self.rejected(self.send(a, b), 'offline')
        self.assertIsNone(self.chat.payload(self.peers, original, guest, self.codec))
        self.assertEqual(self.chat.history(self.peers, guest.session_id, a.pid), ())
        self.assertEqual(self.send(guest, a).status, 'ok')
        self.assertEqual(self.send(a, guest).status, 'ok')
        back = replace(b, session_id='back', guid=81, epoch=2)
        self.peers[b.pid] = back
        self.rejected(self.send(a, back), 'blocked')
        self.rejected(self.send(back, a), 'muted')
        self.assertEqual(self.chat.history(self.peers, back.session_id, a.pid), (original.message,))

    def test_pair_history_and_unread_track_only_retained_incoming_messages(self):
        self.chat = Chat(history_limit=3)
        a, b = self.a, self.b
        self.send(a, b, '一')
        self.send(b, a, '二')
        self.send(a, b, '三')
        self.send(a, b, '四')
        self.send(self.c, b, '五')
        for owner, other in ((a, b), (b, a)):
            for i, expected in enumerate((['三', '四'], ['二'], [])):
                rows = self.chat.history(self.peers, owner.session_id, other.pid,
                                         page=i, page_size=2)
                self.assertEqual([m.text for m in rows], expected)
        self.assertEqual(self.chat.unread(self.peers, b.session_id, a.pid), 2)
        self.assertEqual(self.chat.read(self.peers, b.session_id, a.pid, 1), 1)
        self.assertEqual(self.chat.read(self.peers, b.session_id, a.pid, 9), 0)
        self.assertEqual(self.chat.unread(self.peers, b.session_id, self.c.pid), 1)
        self.assertEqual(self.chat.unread(self.peers, a.session_id, b.pid), 1)
        self.assertEqual(self.chat.read(self.peers, a.session_id, b.pid), 0)
        with self.assertRaisesRegex(ValueError, 'invalid_count'):
            self.chat.read(self.peers, b.session_id, a.pid, -1)
        with self.assertRaisesRegex(ValueError, 'invalid_page'):
            self.chat.history(self.peers, a.session_id, b.pid, page=-1)

    def test_history_payload_uses_owner_identity_and_original_profiles_without_marking_read(self):
        a, b, c = self.a, self.b, self.c
        codec = IdCodec('base64')
        first = self.send(a, b, '黑棋先行')
        self.send(b, a, '白棋后行')
        self.send(c, a, '另开一局')
        del self.peers[a.pid]
        self.peers[b.pid] = replace(b, profile=replace(b.profile, nickname='改名'))
        page = self.chat.history_payload(self.peers, b.session_id, a.pid, codec)
        [decoded], _ = decode_args(encode_args([page]))
        self.assertEqual((decoded['to_pid'], decoded['page']), (codec.wire(a.pid), 0))
        incoming, outgoing = decoded['c']
        self.assertEqual(incoming['time'], first.message.timestamp)
        for row, src, dest, unread in ((incoming, a, b, 1), (outgoing, b, a, 0)):
            self.assertEqual(row['channel'], b'personal')
            self.assertEqual(row['nickname'], src.profile.nickname.encode())
            self.assertEqual(row['to_name'], dest.profile.nickname.encode())
            self.assertEqual(row['entity_id'], codec.wire(src.pid))
            self.assertEqual(row['user_id'], codec.wire(src.pid))
            self.assertEqual(row['to_pid'], codec.wire(dest.pid))
            self.assertEqual(row['unread'], unread)
        self.assertEqual(self.chat.unread(self.peers, b.session_id, a.pid), 1)
        self.assertEqual(self.chat.read(self.peers, b.session_id, a.pid), 0)
        page = self.chat.history_payload(self.peers, b.session_id, a.pid, codec,
                                         page=1, page_size=1)
        self.assertEqual([item['unread'] for item in page['c']], [0])
        self.assertEqual(self.chat.history_payload(self.peers, c.session_id, b.pid, codec)['c'], [])
        with self.assertRaisesRegex(ValueError, 'not_online'):
            self.chat.history_payload(self.peers, a.session_id, b.pid, codec)

    def test_retry_window_is_bounded_and_unique_per_character_across_channels(self):
        for i in range(129):
            self.assertEqual(self.submit(dict(c='world', msg='棋谱'), request_id=i).status, 'ok')
        self.rejected(self.send(self.a, self.b, request_id=1), 'duplicate')
        self.assertEqual(self.send(self.a, self.b, request_id=0).status, 'ok')
        self.assertEqual(self.chat.unread(self.peers, self.b.session_id, self.a.pid), 1)

    def test_cooldown_is_per_sender_and_channel_and_failed_sends_do_not_consume_keys(self):
        now = 1.0
        self.chat = Chat(interval=0.5, clock=lambda: now)
        self.assertEqual(self.send(self.a, self.b).status, 'ok')
        self.rejected(self.send(self.a, self.b, request_id=3), 'rate_limited')
        self.assertEqual(self.send(self.b, self.a).status, 'ok')
        self.assertEqual(self.submit(dict(c='space', msg='白棋')).status, 'ok')
        now += 0.5
        self.assertEqual(self.send(self.a, self.b, request_id=3).status, 'ok')
        for args in (dict(interval=-1), dict(history_limit=0), dict(limit=100)):
            with self.assertRaisesRegex(ValueError, 'invalid_chat_config'):
                Chat(**args)

    def test_public_thresholds_and_persistent_text_without_generic_delay(self):
        from hjyy.services.tw_data import TwData
        tw = TwData.load()
        levels = (3, 10, 11, 20, 21)
        self.assertEqual([tw.space_cooldown(v) for v in levels], [45, 45, 30, 30, 10])
        self.assertEqual([tw.chat_price().cooldown(v) for v in levels], [60, 60, 45, 45, 30])
        now = 0
        self.chat = Chat(interval=60, clock=lambda: now)
        self.chat.persistent = True
        self.chat.space_cooldown = tw.space_cooldown
        msg = dict(c='space', msg='同一地点')
        self.assertEqual(self.submit(msg).status, 'ok')
        for _ in range(3):
            result = self.send(self.a, self.b)
            self.assertEqual(result.status, 'ok')
            self.chat.accept(result.message, None)
        now = 29.999
        self.rejected(self.submit(msg), 'rate_limited')
        now = 30
        self.assertEqual(self.submit(msg).status, 'ok')
