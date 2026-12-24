"""TW phone plan initialization and owner isolation, without a device or live database."""
from hjyy.diagnostics import replay
from hjyy.diagnostics.rpc_catalog import RpcCatalog
from hjyy.entities.avatar_members.registry import Registry
from hjyy.services import equipment
from hjyy.services.tw_export import EXPORT
from hjyy.sync.live import CATALOG, replacements
from hjyy.sync.schema import View
from hjyy.sync.snapshot import creation_props
from hjyy.sync.tw_permissions import verify_permissions
from tests.integration.test_sync_snapshot import simulator_decodes
from tests.unit.test_recovery_consumables_p1b import ConsumablesHarness

FACE = 'rpc_makeup_save_face_plan'
NUM = 'numerical_plan_set_attr'
PREVIEW = dict(face_info=b'\xff\x02' + b'\0'.join([b'', b'', b'21', b'13', b'1', b'0', b'\x01' * 3]),
               face_info_version=2, hair=13, face=21)
PLAN = dict(potential_no=0, secret_plan_no=1, equip_plan={}, dragon_diamond_plan={})


class PersonalPlans(ConsumablesHarness):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.routes = Registry(catalog=RpcCatalog.load(EXPORT)).current.by_name

    async def invoke(self, session, name, *args, err=0):
        route = self.routes[name]
        self.assertEqual((route.arity, route.requires), ((2,), 'catalog'))
        session.reply.reset_mock()
        await route.handler(session, name, args)
        if name == FACE:
            session.reply.assert_awaited_once_with('rpc_makeup_event_back',
                                                   dict(err=err, event=FACE, data={}))
        else:
            session.reply.assert_awaited_once_with('rpc_numerical_plan_back',
                                                   'e_numerical_set_plan', err, {})

    def face_player(self):
        state = self.make_state()
        state['base'].update(face_info=PREVIEW['face_info'], face_info_version=2)
        return self.make_player(state)

    async def test_free_makeup_slots_first_delta_and_single_private_login_root(self):
        verify_permissions(CATALOG)
        world, _, props, session = self.face_player()
        me = props.join('owner', 1, 1)
        props.sent(props.prepare(me))
        await self.invoke(session, FACE, PREVIEW, 1)
        batch = props.prepare(me)
        delta = replacements(props, batch)
        counts = replay.check(props, batch, delta.SerializeToString())
        self.assertEqual((counts['insert'], counts['nested']), (1, 1))
        self.assertEqual([([p.svalue for p in i.path], i.name.svalue) for i in delta.props],
                         [([b'appearance'], b'makeup_plan')])
        props.sent(batch)
        await self.invoke(session, FACE, PREVIEW, 2)
        session.reply.reset_mock()
        await self.routes[FACE].handler(session, FACE, (PREVIEW, 2))
        session.reply.assert_not_awaited()
        self.assertEqual(world.flushed, 2)
        plans = {1: PREVIEW, 2: PREVIEW}
        self.assertEqual(props.snapshot_root('appearance', View.STORE), dict(makeup_plan=plans))
        self.assertNotIn('appearance', props.snapshot(View.OBSERVER))
        login = props.prepare(props.join('relogin', 2, 1))
        msg = creation_props(props, login, appearance=PREVIEW)
        self.assertEqual(sum(i.name.svalue == b'appearance' for i in msg.props), 1)
        self.assertEqual(simulator_decodes(msg)['appearance'], dict(PREVIEW, makeup_plan=plans))
        peer = props.prepare(props.join('peer', 1, 2))
        with self.assertRaises(ValueError):
            creation_props(props, peer, appearance=PREVIEW)

    async def test_makeup_rejects_other_face_version_and_paid_slots(self):
        world, _, props, session = self.face_player()
        for args, err in [((dict(PREVIEW, face_info=PREVIEW['face_info'] + b'other'), 1), 136032),
                          ((dict(PREVIEW, hair=1), 1), 136032),
                          ((dict(PREVIEW, face_info_version=1), 1), 136033),
                          ((PREVIEW, 3), 136028), ((PREVIEW, True), 136028),
                          ((dict(PREVIEW, cur_plan=2), 1), 136028)]:
            await self.invoke(session, FACE, *args, err=err)
        self.assertFalse(world.receipts)
        self.assertFalse(props.has_root('appearance'))

    async def test_plan_update_preserves_fields_and_does_not_switch_equipment(self):
        state = self.make_state(level=69)
        key = equipment.grant(state, self.tw, 101101)
        equipment.move(state, self.tw, key, remove=False)
        world, _, props, session = self.make_player(state)
        worn = props.snapshot_root(equipment.WORN, View.STORE)
        plan = dict(PLAN, equip_plan={key: dict(refine_plan=0, teji_no=-1)})
        await self.invoke(session, NUM, 1, plan)
        await self.invoke(session, NUM, 1, {'equip_plan': plan['equip_plan']})
        for change, code in [({'teji_no': 99}, 181227), ({'refine_plan': 1}, 181223)]:
            invalid = dict(plan['equip_plan'][key], **change)
            await self.invoke(session, NUM, 1, {'equip_plan': {key: invalid}}, err=code)
        self.assertEqual(world.flushed, 1)
        self.assertEqual(props.snapshot_root('numerical_plan', View.STORE), {1: plan})
        self.assertNotIn('numerical_plan', props.snapshot(View.OBSERVER))
        self.assertEqual(props.snapshot_root(equipment.WORN, View.STORE), worn)

    async def test_rejects_locked_or_unsupported_plan_references_atomically(self):
        world, _, props, session = self.make_player(self.make_state())
        await self.invoke(session, NUM, 1, PLAN)
        before = props.snapshot(View.STORE)
        for slot, change, code in [
                (2, {}, 181217), (True, {}, 181217), (1, {'zhenfa_no': 1}, 181218),
                (1, {'potential_no': 1}, 181219), (1, {'renwuzhi_no': 1}, 181220),
                (1, {'secret_plan_no': 2}, 181221), (1, {'diamond_fangan_no': 1}, 181222),
                (1, {'equip_plan': {'foreign': {}}}, 181224),
                (1, {'dragon_diamond_plan': {'foreign': 1}}, 181225),
                (1, {'current_plan_no': 1}, 181228)]:
            await self.invoke(session, NUM, slot, dict(PLAN, **change), err=code)
        self.assertEqual(props.snapshot(View.STORE), before)
        self.assertEqual(world.flushed, 1)
