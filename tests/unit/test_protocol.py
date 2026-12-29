import unittest
from unittest.mock import patch

from generated import client_gate_pb2 as gate, common_pb2 as pb
from hjyy.protocol import methods, prop_codec as props, rpc_index, rpc_router
from hjyy.protocol.entity_id import IdCodec, new_id


class SchemaTests(unittest.TestCase):
    def test_methods_by_descriptor(self):
        methods.verify_schema()
        self.assertEqual(methods.GATE_SERVICE['connect_server'], 2)
        self.assertEqual(methods.GATE_CLIENT['area_create_entity'], 12)
        self.assertEqual(methods.GAME_SERVICE['update_pos_info'], 7)
        self.assertEqual(methods.GAME_SERVICE['entity_method'], 9)

    def test_parse_proto2_required_fields(self):
        for message in (gate.EncryptString, gate.SessionKey, pb.ConnectServerRequest,
                        pb.AreaCreateEntityMsg, pb.AreaMessage, pb.ForwardPosInfo):
            with self.subTest(message=message.DESCRIPTOR.name), self.assertRaises(ValueError):
                methods.parse(message, b'')
        with self.assertRaises(ValueError):
            methods.parse(pb.AreaMessage, b'\x1a\xff')
        self.assertEqual(methods.parse(pb.Void, b''), pb.Void())
        # A present zero-valued required enum is valid; a missing enum is not.
        req = methods.parse(pb.ConnectServerRequest, bytes.fromhex('10 00'))
        self.assertEqual(req.type, pb.ConnectServerRequest.NEW_CONNECTION)
        self.assertTrue(req.HasField('type'))


class PropTests(unittest.TestCase):
    @staticmethod
    def roundtrip(value):
        raw = props.encode(value).SerializeToString()
        return props.decode(methods.parse(pb.PropItem, raw))

    def test_wire_fixtures(self):
        samples = [
            (b'', None), ('1a 00', None), ('1a 02 08 00', 0), ('1a 02 22 00', b''),
            ('1a 05 15 00 00 c0 3f', 1.5), ('1a 09 19 00 00 00 00 00 00 f8 3f', 1.5),
            ('08 2c', []), ('08 2d', {}), ('08 2c 22 06 12 04 1a 02 08 03', [3]),
            ('08 2d 22 0b 12 09 12 03 22 01 6b 1a 02 08 04', {'k': 4}),
        ]
        for sample, expected in samples:
            raw = bytes.fromhex(sample) if sample else b''
            with self.subTest(raw=sample):
                self.assertEqual(props.decode(pb.PropItem.FromString(raw)), expected)

    def test_nested_roundtrip_and_text_boundaries(self):
        value = {'昵称': '少侠', 7: {b'\xff': [0, -1, {}, [], b'', None]}, 'id': b'0123456789ab'}
        self.assertEqual(self.roundtrip(value), {**value, '昵称': '少侠'.encode()})
        self.assertEqual(self.roundtrip({None: 3}), {None: 3})
        self.assertEqual(self.roundtrip([True, False]), [1, 0])
        self.assertEqual(self.roundtrip([-(2**63), 2**63 - 1]), [-(2**63), 2**63 - 1])
        with self.assertRaises(ValueError):
            props.encode(2**63)
        with self.assertRaises(TypeError):
            props.encode(object())

    def test_optional_decimal_rpc_conversion_is_bounded_by_prop_value(self):
        for value in (-(2**63), -2, 0, 2**63 - 1):
            self.assertEqual(props.decimal_int(str(value), signed=True), self.roundtrip(value))
        self.assertEqual(props.decimal_int('001'), 1)
        for text in ('²', '1' * 5000, '--1', str(2**63), str(-2**63 - 1), '', {}):
            self.assertIsNone(props.decimal_int(text, signed=True))
        self.assertIsNone(props.decimal_int('-2'))
        self.assertEqual(self.roundtrip({'²': 1}), {'²': 1})

    def test_float_precision(self):
        self.assertTrue(props.encode(props.Float32(1.25)).value.HasField('fvalue'))
        timestamp = 1_773_119_371.125
        self.assertTrue(props.encode(timestamp).value.HasField('dvalue'))
        self.assertEqual(self.roundtrip(timestamp), timestamp)

    def test_call_forms(self):
        self.assertEqual(props.decode_args(None), ([], {}))
        self.assertEqual(props.decode_args(pb.PropItem()), ([], {}))
        self.assertEqual(props.decode_args(props.encode_args([])), ([], {}))
        self.assertEqual(props.decode_args(props.encode_args([[]])), ([[]], {}))
        kwargs = {'value': 4}
        self.assertEqual(props.decode_args(props.encode_args((), kwargs)), ([], kwargs))
        mixed = props.encode_args((1, 2), kwargs)
        self.assertEqual(props.decode(mixed), {'__args': [1, 2], 'value': 4})
        self.assertEqual(props.decode_args(mixed), ([1, 2], {'value': 4}))
        self.assertEqual(kwargs, {'value': 4})
        with self.assertRaises(ValueError):
            props.encode_args((), {'__args': []})
        for invalid in (1, b'x', {4: 1}, {'__args': 3}):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                props.decode_args(props.encode(invalid))

    def test_reject_ambiguous_properties(self):
        with self.assertRaises(ValueError):
            props.encode({'key': 1, b'key': 2})
        scalar = pb.PropItem(value=pb.PropValue(ivalue=0, svalue=b''))
        duplicate = props.encode({'key': 1})
        duplicate.dict.item.add().CopyFrom(duplicate.dict.item[0])
        missing = props.encode({'key': 1})
        missing.dict.item[0].ClearField('name')
        for invalid in (scalar, duplicate, missing, pb.PropItem(oper=44, value=pb.PropValue())):
            with self.subTest(item=invalid), self.assertRaises(ValueError):
                props.decode(invalid)

    def test_nesting_limit(self):
        value = 1
        for _ in range(props.MAX_DEPTH):
            value = [value]
        self.assertEqual(self.roundtrip(value), value)
        with self.assertRaises(ValueError):
            props.encode([value])
        payload = props.encode([])
        payload.dict.item.add().CopyFrom(props.encode(value))
        with self.assertRaises(ValueError):
            props.decode(payload)


class IdTests(unittest.TestCase):
    def test_both_protocol_profiles(self):
        raw = bytes(range(12))
        for mode, wire, text in (
            ('raw', raw, '000102030405060708090a0b'),
            ('base64', b'AAECAwQFBgcICQoL', 'AAECAwQFBgcICQoL'),
        ):
            codec = IdCodec(mode)
            self.assertEqual(codec.wire(raw), wire)
            self.assertEqual(codec.text(raw), text)
            for form in (text, text.encode(), wire):
                self.assertEqual(codec.parse(form), raw)
        ids = {new_id() for _ in range(1024)}
        self.assertEqual(len(ids), 1024)
        self.assertTrue(all(len(raw_id) == 12 for raw_id in ids))

    def test_malformed_ids(self):
        with self.assertRaises(ValueError):
            IdCodec('bad')
        for codec in (IdCodec(), IdCodec('base64')):
            with self.assertRaises(ValueError):
                codec.wire(b'bad')
            for invalid in (None, 'xx', 'v' * 24, '?' * 16, 'a' * 15 + '=', '0' * 22 + '  '):
                with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                    codec.parse(invalid)


class RpcTests(unittest.TestCase):
    def test_all_published_indices(self):
        # Fixed decimal values transcribed from the offline engine specification §3.3.
        expected = {
            'check_version': 1980210437, 'sdk_login': 459960528,
            'create_player': 527142220, 'player_login': 144050359,
            'account_heart_bit': 450422438, 'remove_player': 1752834338,
            'recover_player_in_place': 1487527196, 'move_players_to_history': 574934160,
            'recover_role_from_history': 1352527444, 'recover_player_try_new_nickname': 1859532293,
            'become_player': 1487976255, 'rpc_hotfix': 1705565598,
            'show_player': 1758354496, 'login_fail': 656485498,
            'heart_bit_callback': 1829008305, 'need_queue_up': 1764111000,
            'show_server_error_code': 119330726, 'logout_by_other': 443573151,
            'on_relay_to_avatar': 975516331, 'update_reconnectkey': 2122911156,
            'on_teleport_in': 90257437, 'on_teleport_out': 401927200,
            'on_transform_updated': 1448340713, 'client_sync': 1164740750,
            'client_sync_with_errcode': 625766994, 'call_client_just_for_sync_property': 497370341,
            'avatar_heart_bit': 47591700, 'time_sync': 960865105, 'call_other_clients': 2005453277,
        }
        for method, index in expected.items():
            with self.subTest(method=method):
                self.assertEqual(rpc_index.calculate_rpc_index(method), index)
                self.assertEqual(rpc_index.lookup(index), method)
        self.assertIsNone(rpc_index.lookup(-1))

    def test_ambiguous_registration(self):
        with self.assertRaises(ValueError):
            rpc_index.build_index(['time_sync', 'time_sync'])
        with patch.object(rpc_index, 'calculate_rpc_index', return_value=7):
            with self.assertRaises(ValueError):
                rpc_index.build_index(['a', 'b'])

    def test_state_direction_and_entity(self):
        for state in ('WAIT_VERSION', 'WAIT_LOGIN', 'CHARACTER_SELECT'):
            self.assertEqual(rpc_router.resolve('Account', state, 450422438), 'account_heart_bit')
        for state, name in [('WAIT_VERSION', 'check_version'), ('WAIT_LOGIN', 'sdk_login'),
                            ('CHARACTER_SELECT', 'player_login'), ('CHARACTER_SELECT', 'create_player')]:
            index = rpc_index.calculate_rpc_index(name)
            self.assertEqual(rpc_router.resolve('Account', state, index), name)
            with self.assertRaises(ValueError):
                rpc_router.resolve('Account', 'IN_GAME', index)
            with self.assertRaises(ValueError):
                rpc_router.resolve('PlayerAvatar', state, index)
        self.assertEqual(rpc_router.resolve('PlayerAvatar', 'IN_GAME', 960865105), 'time_sync')
        self.assertEqual(rpc_router.resolve('PlayerAvatar', 'IN_GAME', 47591700), 'avatar_heart_bit')
        # Downlink-only, known but unimplemented, unknown.
        for index in (1487976255, 1752834338, 12345):
            self.assertIsNone(rpc_router.resolve('Account', 'CHARACTER_SELECT', index))

    def test_map_report_follows_active_entity(self):
        index = 1180634846
        for entity, phase in [('Account', 'CHARACTER_SELECT'), ('PlayerAvatar', 'IN_GAME')]:
            self.assertEqual(rpc_router.resolve(entity, phase, index), 'space_sync_not_download')
        for entity, phase in [('Account', 'WAIT_LOGIN'), ('PlayerAvatar', 'CHARACTER_SELECT'),
                              ('Account', 'IN_GAME'), ('PlayerAvatar', 'CLOSED')]:
            with self.subTest(entity=entity, phase=phase), self.assertRaises(ValueError):
                rpc_router.resolve(entity, phase, index)

    def test_arity(self):
        rpc_router.validate_arity('player_login', [b'pid'])
        rpc_router.validate_arity('player_login', [b'pid', True])
        rpc_router.validate_arity('account_heart_bit', [])
        for name, args in (('player_login', []), ('account_heart_bit', [1]), ('sdk_login', [{}])):
            with self.assertRaises(ValueError):
                rpc_router.validate_arity(name, args)
