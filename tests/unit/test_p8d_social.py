"""P8-D social (mentor 师徒 + jieyi 结义) tests on disposable checkpoints.

server-only draft: no TW client has run these flows. The harness mirrors
test_guild_p4c.GuildCase: the real World.change_locked commit path, the real
SQLite checkpoint store and the real Avatar RPC encoding. The composed schema is
LIVE plus p8_social.ROOTS; nothing in product modules is patched except the
service clocks (_now) for time travel.

Table values asserted here come from world.tw: mentor_basic (apprentice floor 9,
limit 115, master level 62, graduate level 115 / xiuwei 8000), mentor_skills
(identity 1/2; skill 4 active with cd 360), mentor_chuangong (last_time 60,
invitation_cd 10), mentor_chuangong_effect (stuff 204016/204017 -> effect 1/2),
mentor_task_data (taoli 200, shimen_exp 70), jieyi_config (water_times 3,
water_cd 1h, change_name_fee 500, getback_cd 168h, skill_replace_times 1,
item_time 14d, week_max 700), jieyi_score (stage thresholds, max_member 5),
jieyi_stage_skill, jieyi_accelerate_task, jieyi_season_reward[1] (score 5500),
jieyi_achievement[11960501], jieyi_mount_sysd[1] (qingyi 160000 level 9
mail 333106).
"""
import asyncio
import copy
from datetime import datetime
from contextlib import contextmanager
from dataclasses import replace
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from generated import common_pb2 as pb
from hjyy.diagnostics.rpc_catalog import RpcCatalog
from hjyy.entities.avatar_members import imp_p8_social
from hjyy.entities.avatar_members.registry import Registry
from hjyy.entities.base import Entity
from hjyy.protocol.entity_id import IdCodec, new_id
from hjyy.protocol.rpc_index import calculate_rpc_index
from hjyy.services import p8_jieyi, p8_mentor
from hjyy.services.runtime import World
from hjyy.services.tw_data import TwData
from hjyy.services.tw_export import EXPORT
from hjyy.storage.database import Database
from hjyy.storage.models import Character
from hjyy.sync import p8_social, tw_permissions
from hjyy.sync.live import CATALOG, LIVE, LIVE_VERSION, defaults
from hjyy.sync.schema import View
from hjyy.sync.tw_permissions import verify_permissions
from tests.simulator.protocol import read_prop

NOW = 1_800_000_000
HOST = 1
ROUTES = imp_p8_social.ROUTES

REQUIRED_MENTOR = (
    'student_apply_master', 'student_apply_personal_master', 'student_post_application',
    'student_tackle_recruitment', 'student_tackle_personal_recruitment',
    'mentor_pull_application', 'mentor_pull_recruitment', 'mentor_clear_request',
    'rpc_mentor_real_recruit_personal_student', 'mentor_begin_out_of_mentor',
    'mentor_request_delete_relation', 'mentor_confirm_delete_relation_request',
    'mentor_try_request_chuangong', 'mentor_try_request_chuangong_by_student',
    'mentor_confirm_chuangong', 'mentor_confirm_chuangong_by_master',
    'mentor_stop_chuangong', 'mentor_unlock_chuangong_effect',
    'mentor_equip_chuangong_effect', 'refresh_mentor_task',
    'rpc_mentor_skill_load', 'rpc_mentor_skill_unload', 'rpc_mentor_skill_use',
)
REQUIRED_JIEYI = (
    'jieyi_create_team', 'jieyi_invite', 'jieyi_invite_vote_reply', 'jieyi_vote_reply',
    'jieyi_quit', 'jieyi_kick_player', 'jieyi_demise_leader',
    'jieyi_modify_team_name', 'pull_jieyi_data', 'jieyi_get_seed', 'jieyi_get_tree',
    'jieyi_watering', 'jieyi_get_letter', 'jieyi_set_skill', 'jieyi_reset_skill',
    'rpc_get_jieyi_team_mount', 'jieyi_fetch_accelerate_task',
    'jieyi_request_season_reward', 'jieyi_recruit_create', 'jieyi_recruit_find',
    'jieyi_recruit_apply', 'jieyi_recruit_get_self',
)
NEW_RECRUIT = (
    'jieyi_recruit_new_publish', 'jieyi_recruit_new_get_info',
    'jieyi_recruit_new_get_self_person_info', 'jieyi_recruit_new_get_self_team_info',
    'jieyi_recruit_new_invite_person', 'jieyi_recruit_new_request_team',
    'jieyi_recruit_new_delete_person', 'jieyi_recruit_new_delete_team',
    'jieyi_recruit_new_delete',
)


def compose(schema):
    return replace(schema, children={**schema.children, **p8_social.ROOTS})


SCHEMA = compose(LIVE)
CATALOG_SCHEMA = compose(CATALOG)


@contextmanager
def clock(module, start=NOW):
    now = [start]
    with patch.object(module, '_now', side_effect=lambda: now[0]):
        yield now


class Gaps:
    def __init__(self):
        self.records, self.errors = [], []

    def record(self, category, subject, reason, session=None):
        self.records.append((category, subject, reason))

    def error(self, exc, session=None):
        self.errors.append(exc)


class Session:
    def __init__(self, app, char, guid):
        self.app, self.char = app, char
        self.state, self.is_simulator = 'IN_GAME', False
        self.entity = Entity('Avatar', app.codec.wire(new_id()), guid)
        self.conn = SimpleNamespace(abort=lambda: None)
        self.sent = []   # ('properties', delivery) and (rpc name, args)

    async def reply(self, name, *args):
        _, payload = self.entity.rpc(name, *args)
        self.sent.append((name, read_prop(pb.AreaMessage.FromString(payload).param) or []))


class Host:
    change_locked = World.change_locked
    _commit_locked = World._commit_locked
    _validate_inventory = World._validate_inventory

    def __init__(self, db, tw):
        self.app = SimpleNamespace(
            world=self, db=db, codec=IdCodec('base64'), gaps=Gaps(),
            config=SimpleNamespace(server_id=HOST, catalog_items=False, exported_world=False))
        self.tw = tw
        self.players = {}
        self.normal_items = self.task_items = None

    async def flush_owner(self, player):
        assert player.lock.locked()
        document = player.actor.properties
        delivery = document.prepare(player.owner)
        if delivery is not None:
            player.session.sent.append(('properties', delivery))
            document.sent(delivery)


class SocialCase(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls):
        cls.tw = TwData.load()
        cls.registry = Registry(catalog=RpcCatalog.load(EXPORT)).current

    async def asyncSetUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.db = Database(Path(temp.name) / 'social.db')
        await self.db.open()
        self.addAsyncCleanup(self.close_current)
        await self.db.enable_properties()
        self.world = Host(self.db, self.tw)
        self.guids = 1000

    async def close_current(self):
        await self.db.close()

    async def load(self, char, guid, base):
        data = defaults(char, guid, HOST)
        data['base'].update(base)
        p8_social.restore(data)
        return await self.db.load_properties(char.id, guid, SCHEMA, LIVE_VERSION, data,
                                             post_restore=p8_social.restore)

    def connect(self, char, document, spaceno):
        session = Session(self.world.app, char, document.guid)
        player = SimpleNamespace(
            session=session, lock=asyncio.Lock(), pending=False, pending_finish=None,
            owner=document.join(f'session-{document.guid}', 1, document.guid),
            actor=SimpleNamespace(
                guid=document.guid, properties=document,
                body=SimpleNamespace(spaceno=spaceno, level=char.level,
                                     position=self.tw.get('scene_info', 74)['entrance'])))
        self.world.players[document.guid] = player
        return player

    async def player(self, *, level=10, gold=0, body_type=0, spaceno=10001, **base):
        self.guids += 1
        account = await self.db.login(f'social_{self.guids}')
        char = Character(new_id(), f'俠客{self.guids}', level, 3, body_type, {}, 74,
                         (0.0, 0.0, 0.0), 0.0, NOW)
        await self.db.create(account, HOST, char, b'')
        document = await self.load(char, self.guids, dict(base, gold=gold))
        player = self.connect(char, document, spaceno)
        player.base = dict(base, gold=gold)
        return player

    async def cold_start(self, *players):
        path = self.db.path
        await self.db.close()
        self.db = Database(path)
        await self.db.open()
        await self.db.enable_properties()
        self.world = Host(self.db, self.tw)
        result = []
        for old in players:
            self.guids += 1
            char = old.session.char
            document = await self.load(char, self.guids, old.base)
            p = self.connect(char, document, old.actor.body.spaceno)
            p.base = old.base
            result.append(p)
        return result

    async def call(self, player, name, *args):
        routed = self.registry.by_index[calculate_rpc_index(name)]
        self.assertEqual(routed, name)
        method = self.registry.by_name[routed]
        self.assertEqual(method.match_keywords(len(args), {}), ())
        self.assertIn(len(args), method.arity)
        handler = method.handler
        start = len(player.session.sent)
        await handler(player.session, name, list(args))
        self.assertFalse(player.lock.locked())
        return [item for item in player.session.sent[start:] if item[0] != 'properties']

    def wire(self, player):
        return self.world.app.codec.wire(player.session.char.id)

    def text(self, value):
        return value.decode() if isinstance(value, bytes) else value

    def base(self, player):
        return player.actor.properties.snapshot_root('base', View.STORE)

    def root(self, player, name='jieyi_data'):
        view = View.OWNER if name.startswith('mentor') else View.STORE
        return player.actor.properties.snapshot_root(name, view)

    def default_root(self, name):
        view = View.OWNER if name.startswith('mentor') else View.STORE
        return p8_social.ROOTS[name].project(p8_social.defaults()[name], view)

    def events(self, rows, name='mentor_do_event'):
        return [args[0] for n, args in rows if n == name]

    def one(self, rows, name='mentor_do_event'):
        items = self.events(rows, name)
        self.assertEqual(len(items), 1, (name, rows))
        return items[0]

    def ment(self, rows):
        items = self.events(rows, 'mentor_do_event')
        self.assertTrue(items, rows)
        return items[0]

    def jie(self, rows):
        return self.one(rows, 'rpc_jieyi_event')

    def all_events(self, player, name='mentor_do_event'):
        return [args[0] for n, args in player.session.sent
                if n == name and args and isinstance(args[0], dict)]

    def backs(self, rows, name):
        return [args for n, args in rows if n == name]

    async def change(self, player, mutate, op='test:change'):
        async with player.lock:
            receipt = await self.world.change_locked(player, op, mutate)
        await self.world.app.db.delivered(receipt)


class Contract(unittest.TestCase):
    def test_routes_are_assigned_client_methods_without_registry_conflicts(self):
        self.assertTrue(set(REQUIRED_MENTOR) <= set(p8_mentor.ARITY))
        self.assertTrue(set(REQUIRED_JIEYI) <= set(p8_jieyi.ARITY))
        self.assertTrue(set(NEW_RECRUIT) <= set(p8_jieyi.ARITY))
        self.assertEqual(len(p8_mentor.ARITY), 29)
        self.assertEqual(len(p8_jieyi.ARITY), 31)
        # mentor_pull_recruitment is already owned by imp_local_queries.
        self.assertEqual(set(ROUTES), (set(p8_mentor.ARITY) - {'mentor_pull_recruitment'})
                         | set(p8_jieyi.ARITY))
        self.assertEqual(set(p8_mentor.ARITY), set(p8_mentor.HANDLERS))
        self.assertEqual(set(p8_jieyi.ARITY), set(p8_jieyi.HANDLERS))
        catalog = RpcCatalog.load(EXPORT)
        snapshot = Registry(catalog=catalog).current
        self.assertIn('mentor_pull_recruitment', snapshot.modules['imp_local_queries'])
        self.assertNotIn('mentor_pull_recruitment', snapshot.modules['imp_p8_social'])
        for name, method in ROUTES.items():
            self.assertEqual(method.requires, 'catalog', name)
            self.assertEqual(snapshot.by_name[name].arity, method.arity, name)
            self.assertIn(name, snapshot.modules['imp_p8_social'])

    def test_permissions_roots_are_private_and_restore_keeps_saved_values(self):
        with patch.dict(tw_permissions._GROUPS, p8_social.PERMISSIONS_GROUPS):
            tw_permissions._members.cache_clear()
            try:
                verify_permissions(SCHEMA)
                verify_permissions(CATALOG_SCHEMA)
            finally:
                tw_permissions._members.cache_clear()
        defaults_ = p8_social.defaults()
        self.assertEqual(set(defaults_), set(p8_social.ROOTS))
        SCHEMA.validate(defaults_)
        for root, rule in p8_social.ROOTS.items():
            self.assertEqual(rule.project(defaults_[root], View.OBSERVER), {}, root)
            owner = rule.project(defaults_[root], View.OWNER)
            self.assertEqual(rule.project(owner, View.OWNER), owner, root)
        data = {}
        p8_social.restore(data)
        p8_social.restore(data)
        self.assertEqual(data, defaults_)
        data['jieyi_data']['jid'] = 'kept'
        data['mentor']['taolizhi'] = 7
        data['jieyi_data']['tree_info']['spaceno'] = 10001
        p8_social.restore(data)
        self.assertEqual((data['jieyi_data']['jid'], data['mentor']['taolizhi'],
                          data['jieyi_data']['tree_info']['spaceno']), ('kept', 7, 10001))


class MentorFlow(SocialCase):
    async def test_recruitment_filters_via_registry_require_active_poster(self):
        teacher, student = await self.player(level=62), await self.player(level=10)
        await self.player(level=73)  # eligible but has never published
        async def pull(filters):
            event = self.ment(await self.call(student, 'mentor_pull_recruitment', filters))
            self.assertEqual((event['event'], event['errcode']), (p8_mentor.E_PULL_RECRUITMENT, 0))
            return event['data']

        with clock(p8_mentor) as now:
            self.assertEqual(await pull({'school': 0}), {})
            await self.call(teacher, 'master_post_recruitment', '收徒')
            self.assertEqual(await pull({'school': 1}), {})
            self.assertEqual(await pull({'nickname': '無此人'}), {})
            result = await pull({'school': 3})
            self.assertEqual(len(result), 1)
            (row,) = result.values()
            self.assertEqual(row['id'], self.wire(teacher))
            self.assertEqual(row['nickname'], teacher.session.char.nickname.encode())
            self.assertEqual(row['msg'], '收徒'.encode())
            teacher, student = await self.cold_start(teacher, student)
            self.assertEqual(await pull({'school': 3}), result)
            now[0] += p8_mentor.POSTER_EXPIRE_GAP
            self.assertEqual(await pull({'school': 0}), {})

    async def relate(self, master, student):
        rows = await self.call(student, 'student_apply_master', self.wire(master), '')
        self.assertEqual(self.ment(rows)['errcode'], 0)
        rows = await self.call(master, 'master_tackle_application', self.wire(student), True)
        ev = self.ment(rows)
        self.assertEqual(ev['errcode'], 0)
        self.assertEqual(ev['data']['relation_cmd'], p8_mentor.ADD_RELATION_CMD)
        self.assertEqual(self.root(master, 'mentor')['my_students'].get(self.wire(student)), 0)

    async def give_stuff(self, player, no, key='aaaaaaaaaaaaaaaaaaaaaaaa'):
        def mutate(doc):
            p8_social.restore(doc)
            doc['mentor_stuffs_data'][key] = {
                'No': no, 'index': 1, 'wrap_count': 1, 'bind': 1,
                'stuff_add_ts': NOW, 'ts_got': NOW}
            return b'test:give_stuff'

        await self.change(player, mutate, 'test:give_stuff')

    async def test_posters_pull_lists_and_message_validation(self):
        teacher = await self.player(level=62)
        student = await self.player(level=10)
        with clock(p8_mentor) as now:
            rows = await self.call(student, 'student_post_application', '求師父指點')
            ev = self.ment(rows)
            self.assertEqual((ev['event'], ev['errcode']), (p8_mentor.E_UPDATE_APPLICATION, 0))
            self.assertEqual(ev['data']['content'], '求師父指點'.encode())
            self.assertEqual(ev['data']['type'], p8_mentor.POSTER_TYPE_APPLY)
            self.assertEqual(self.root(student, 'mentor')['my_poster'][1]['content'], '求師父指點')
            for bad in ('', '   ', '長' * 201, b'\xff\xfe'):
                rows = await self.call(student, 'student_post_application', bad)
                self.assertEqual(self.ment(rows)['errcode'], p8_mentor.ERR_INVALID_MSG, bad)
            rows = await self.call(student, 'student_post_application', '再來一帖')
            self.assertEqual(self.ment(rows)['errcode'], p8_mentor.ERR_MODIFY_POSTER_TOO_FREQUENT)

            rows = await self.call(teacher, 'master_post_recruitment', '收徒')
            ev = self.ment(rows)
            self.assertEqual((ev['event'], ev['errcode']), (p8_mentor.E_UPDATE_RECRUITMENT, 0))
            self.assertEqual(self.root(teacher, 'mentor')['my_poster'][2]['content'], '收徒')

            rows = await self.call(student, 'mentor_pull_recruitment', {})
            ev = self.ment(rows)
            self.assertEqual((ev['event'], ev['errcode']), (p8_mentor.E_PULL_RECRUITMENT, 0))
            self.assertEqual(ev['filter'], {})
            listed = {row['id']: row for row in ev['data'].values()}
            self.assertIn(self.wire(teacher), listed)
            self.assertEqual(listed[self.wire(teacher)]['msg'], '收徒'.encode())

            rows = await self.call(student, 'student_apply_master', self.wire(teacher), '')
            self.assertEqual(self.ment(rows)['errcode'], 0)
            rows = await self.call(teacher, 'mentor_pull_application', {'level': 10})
            ev = self.ment(rows)
            self.assertEqual((ev['event'], ev['errcode']), (p8_mentor.E_PULL_APPLICATION, 0))
            self.assertEqual(ev['filter'], {'level': 10})
            self.assertEqual([row['id'] for row in ev['data'].values()], [self.wire(student)])

    async def test_apply_relation_refusals_and_accept_flow(self):
        teacher = await self.player(level=62)
        young = await self.player(level=8)
        senior = await self.player(level=116)
        weak = await self.player(level=50)
        student = await self.player(level=10)
        with clock(p8_mentor) as now:
            for actor, target, code in (
                    (young, self.wire(teacher), p8_mentor.ERR_LEVEL_LIMIT_DOWN),
                    (senior, self.wire(teacher), p8_mentor.ERR_LEVEL_LIMIT_UP),
                    (student, self.wire(weak), p8_mentor.ERR_TARGET_NOT_QUALIFIED_MASTER),
                    (student, self.wire(student), p8_mentor.ERR_TARGET_NOT_LOCAL),
                    (student, 'bad', p8_mentor.ERR_TARGET_NOT_LOCAL),
                    (student, b'\x00' * 12, p8_mentor.ERR_TARGET_NOT_LOCAL)):
                rows = await self.call(actor, 'student_apply_master', target, '')
                self.assertEqual(self.ment(rows)['errcode'], code, (actor.session.char.nickname, code))

            rows = await self.call(student, 'student_apply_master', self.wire(teacher), '')
            ev = self.ment(rows)
            self.assertEqual((ev['event'], ev['errcode']), (p8_mentor.E_APPLY_MASTER, 0))
            self.assertEqual(ev['data']['master_id'], self.wire(teacher))
            self.assertEqual(ev['data']['student_id'], self.wire(student))
            self.assertTrue(any(x['event'] == p8_mentor.E_APPLY_MASTER_NOTIFY
                                and x['data']['pid'] == self.wire(student)
                                for x in self.all_events(teacher)))
            self.assertIn(self.wire(student), self.root(teacher, 'mentor')['apply_request'])

            rows = await self.call(student, 'student_apply_master', self.wire(teacher), '')
            self.assertEqual(self.ment(rows)['errcode'], p8_mentor.ERR_TOO_MUCH_REQUEST)

            # a full request queue refuses one more application
            late = await self.player(level=10)
            def full(doc):
                doc['mentor']['apply_request'] = {
                    bytes([i]) * 12: now[0] for i in range(1, 11)}
                return b'test:full'
            await self.change(teacher, full, 'test:full')
            rows = await self.call(late, 'student_apply_master', self.wire(teacher), '')
            self.assertEqual(self.ment(rows)['errcode'], p8_mentor.ERR_TARGET_TOO_MUCH_REQUEST)

            # restore the real pending request and accept it
            def one(doc):
                doc['mentor']['apply_request'] = {self.wire(student): now[0]}
                return b'test:one'
            await self.change(teacher, one, 'test:one')
            rows = await self.call(teacher, 'master_tackle_application', self.wire(student), True)
            ev = self.ment(rows)
            self.assertEqual((ev['event'], ev['errcode']), (p8_mentor.E_TACKLE_APPLICATION, 0))
            self.assertEqual(ev['data']['relation_cmd'], p8_mentor.ADD_RELATION_CMD)
            mroot, sroot = self.root(teacher, 'mentor'), self.root(student, 'mentor')
            self.assertEqual(mroot['my_students'].get(self.wire(student)), 0)
            self.assertEqual(mroot['active_student_count'], 1)
            self.assertEqual(mroot['is_qualified'], 1)
            self.assertEqual(sroot['my_master'], self.wire(teacher))
            self.assertEqual(sroot['new_master'], self.wire(teacher))
            self.assertTrue(any(x['event'] == p8_mentor.E_MODIFY_RELATION_NOTIFY
                                and x['data']['relation_cmd'] == p8_mentor.ADD_RELATION_CMD
                                for x in self.all_events(student)))
            self.assertTrue(any(x['event'] == p8_mentor.E_TACKLE_REQUEST_NOTIFY
                                and x['data']['choice'] == 1
                                for x in self.all_events(student)))

            rows = await self.call(student, 'student_apply_master', self.wire(teacher), '')
            self.assertEqual(self.ment(rows)['errcode'], p8_mentor.ERR_ALREADY_HAS_MASTER)
            rows = await self.call(teacher, 'student_apply_master', self.wire(student), '')
            self.assertEqual(self.ment(rows)['errcode'], p8_mentor.ERR_QUALIFIED_MASTER)

            # decline flow
            rows = await self.call(late, 'student_apply_master', self.wire(teacher), '')
            self.assertEqual(self.ment(rows)['errcode'], 0)
            rows = await self.call(teacher, 'master_tackle_application', self.wire(late), False)
            ev = self.ment(rows)
            self.assertEqual((ev['event'], ev['errcode'], ev['data']['choice']),
                             (p8_mentor.E_TACKLE_APPLICATION, 0, 0))
            self.assertNotIn(self.wire(late), self.root(teacher, 'mentor')['apply_request'])
            self.assertTrue(any(x['event'] == p8_mentor.E_TACKLE_REQUEST_NOTIFY
                                and x['data']['choice'] == 0 for x in self.all_events(late)))
            rows = await self.call(teacher, 'master_tackle_application', self.wire(late), True)
            self.assertEqual(self.ment(rows)['errcode'], p8_mentor.ERR_NO_SUCH_REQUEST)

            rows = await self.call(late, 'student_apply_master', self.wire(teacher), '')
            self.assertEqual(self.ment(rows)['errcode'], 0)
            rows = await self.call(teacher, 'mentor_clear_request')
            ev = self.ment(rows)
            self.assertEqual((ev['event'], ev['errcode']), (p8_mentor.E_CLEAR_REQUEST, 0))
            self.assertEqual(self.root(teacher, 'mentor')['apply_request'], {})

    async def test_recruit_student_tackle_recruitment_and_clear(self):
        teacher = await self.player(level=62)
        weak = await self.player(level=50)
        student = await self.player(level=10)
        other = await self.player(level=10)
        with clock(p8_mentor):
            rows = await self.call(weak, 'master_recruit_student', self.wire(student), '')
            self.assertEqual(self.ment(rows)['errcode'], p8_mentor.ERR_NOT_QUALIFIED_MASTER)
            rows = await self.call(teacher, 'master_recruit_student', self.wire(teacher), '')
            self.assertEqual(self.ment(rows)['errcode'], p8_mentor.ERR_TARGET_NOT_LOCAL)
            rows = await self.call(teacher, 'master_recruit_student', self.wire(student), '')
            ev = self.ment(rows)
            self.assertEqual((ev['event'], ev['errcode']), (p8_mentor.E_RECRUIT_STUDENT, 0))
            self.assertIn(self.wire(teacher), self.root(student, 'mentor')['recruit_request'])
            self.assertTrue(any(x['event'] == p8_mentor.E_RECRUIT_STUDENT_NOTIFY
                                for x in self.all_events(student)))

            rows = await self.call(other, 'student_tackle_recruitment', self.wire(teacher), True)
            self.assertEqual(self.ment(rows)['errcode'], p8_mentor.ERR_NO_SUCH_REQUEST)
            rows = await self.call(student, 'student_tackle_recruitment', self.wire(teacher), False)
            ev = self.ment(rows)
            self.assertEqual((ev['event'], ev['errcode'], ev['data']['choice']),
                             (p8_mentor.E_TACKLE_RECRUITMENT, 0, 0))
            self.assertNotIn(self.wire(teacher), self.root(student, 'mentor')['recruit_request'])

            rows = await self.call(teacher, 'master_recruit_student', self.wire(student), '')
            self.assertEqual(self.ment(rows)['errcode'], 0)
            rows = await self.call(student, 'student_tackle_recruitment', self.wire(teacher), True)
            ev = self.ment(rows)
            self.assertEqual((ev['event'], ev['errcode']), (p8_mentor.E_TACKLE_RECRUITMENT, 0))
            self.assertEqual(ev['data']['relation_cmd'], p8_mentor.ADD_RELATION_CMD)
            self.assertEqual(self.root(student, 'mentor')['my_master'], self.wire(teacher))
            self.assertEqual(self.root(teacher, 'mentor')['my_students'].get(self.wire(student)), 0)

            rows = await self.call(teacher, 'master_recruit_student', self.wire(student), '')
            self.assertEqual(self.ment(rows)['errcode'], p8_mentor.ERR_TARGET_ALREADY_HAS_MASTER)

            rows = await self.call(teacher, 'master_recruit_student', self.wire(other), '')
            self.assertEqual(self.ment(rows)['errcode'], 0)
            self.assertIn(self.wire(teacher), self.root(other, 'mentor')['recruit_request'])
            rows = await self.call(other, 'mentor_clear_request')
            self.assertEqual(self.ment(rows)['errcode'], 0)
            self.assertEqual(self.root(other, 'mentor')['recruit_request'], {})

    async def test_personal_relation_apply_recruit_and_finalize(self):
        teacher = await self.player(level=62)
        weak = await self.player(level=50)
        student = await self.player(level=10)
        student2 = await self.player(level=10)
        with clock(p8_mentor):
            rows = await self.call(student, 'student_apply_personal_master', self.wire(weak), '')
            self.assertEqual(self.ment(rows)['errcode'],
                             p8_mentor.ERR_NOT_QUALIFIED_PERSONAL_MASTER)
            rows = await self.call(student, 'student_apply_personal_master', self.wire(teacher), '')
            ev = self.ment(rows)
            self.assertEqual((ev['event'], ev['errcode']), (p8_mentor.E_APPLY_PERSONAL_MASTER, 0))
            self.assertIn(self.wire(student), self.root(teacher, 'mentor')['apply_request'])
            self.assertTrue(any(x['event'] == p8_mentor.E_APPLY_PERSONAL_MASTER_NOTIFY
                                for x in self.all_events(teacher)))
            rows = await self.call(teacher, 'master_tackle_personal_application',
                                   self.wire(student), True)
            ev = self.ment(rows)
            self.assertEqual((ev['event'], ev['errcode']),
                             (p8_mentor.E_TACKLE_PERSONAL_APPLICATION, 0))
            self.assertEqual(ev['data']['relation_cmd'], p8_mentor.ADD_PERSONAL_RELATION_CMD)
            self.assertEqual(self.root(teacher, 'mentor')['personal_student'], self.wire(student))
            self.assertEqual(self.root(teacher, 'mentor')['is_personal_qualified'], 1)
            self.assertEqual(self.root(student, 'mentor')['personal_master'], self.wire(teacher))
            rows = await self.call(teacher, 'rpc_mentor_real_recruit_personal_student',
                                   self.wire(student))
            ev = self.ment(rows)
            self.assertEqual((ev['event'], ev['errcode']),
                             (p8_mentor.E_MENTOR_REAL_RECRUIT_PERSONAL_STUDENT, 0))
            self.assertEqual(ev['data']['relation_cmd'], p8_mentor.ADD_PERSONAL_RELATION_CMD)
            self.assertTrue(any(x['event'] == p8_mentor.E_MODIFY_RELATION_NOTIFY
                                and x['data']['relation_cmd'] == p8_mentor.ADD_PERSONAL_RELATION_CMD
                                for x in self.all_events(student)))

            rows = await self.call(student2, 'student_apply_personal_master', self.wire(teacher), '')
            self.assertEqual(self.ment(rows)['errcode'],
                             p8_mentor.ERR_OTHER_ALREADY_HAS_PERSONAL_RELATION)

            teacher2 = await self.player(level=62)
            rows = await self.call(teacher2, 'master_recruit_personal_student',
                                   self.wire(student2), '')
            ev = self.ment(rows)
            self.assertEqual((ev['event'], ev['errcode']),
                             (p8_mentor.E_RECRUIT_PERSONAL_STUDENT, 0))
            self.assertIn(self.wire(teacher2), self.root(student2, 'mentor')['recruit_request'])
            rows = await self.call(student2, 'student_tackle_personal_recruitment',
                                   self.wire(teacher2), False)
            self.assertEqual(self.ment(rows)['data']['choice'], 0)
            rows = await self.call(teacher2, 'master_recruit_personal_student',
                                   self.wire(student2), '')
            self.assertEqual(self.ment(rows)['errcode'], 0)
            rows = await self.call(student2, 'student_tackle_personal_recruitment',
                                   self.wire(teacher2), True)
            ev = self.ment(rows)
            self.assertEqual((ev['event'], ev['errcode']),
                             (p8_mentor.E_TACKLE_PERSONAL_RECRUITMENT, 0))
            self.assertEqual(ev['data']['relation_cmd'], p8_mentor.ADD_PERSONAL_RELATION_CMD)
            self.assertEqual(self.root(student2, 'mentor')['personal_master'], self.wire(teacher2))
            self.assertEqual(self.root(teacher2, 'mentor')['personal_student'], self.wire(student2))

            rows = await self.call(teacher, 'rpc_mentor_real_recruit_personal_student',
                                   self.wire(student2))
            self.assertEqual(self.ment(rows)['errcode'], p8_mentor.ERR_NO_SUCH_REQUEST)

    async def test_refresh_mentor_task_uses_archive_rows(self):
        player = await self.player(level=62)
        basic = self.tw.rows['mentor_basic'][1]
        ids = sorted(self.tw.rows['mentor_task_data'])
        common = ids[:basic['common_task']]
        personal = ids[basic['common_task']:basic['common_task'] + basic['personal_task']]
        with clock(p8_mentor):
            rows = await self.call(player, 'refresh_mentor_task')
            ev = self.ment(rows)
            self.assertEqual((ev['event'], ev['errcode']), (0, 0))
            tasks = ev['data']['tasks']
            self.assertEqual({int(k) for k in tasks['0']}, set(common))
            self.assertEqual({int(k) for k in tasks['1']}, set(personal))
            self.assertEqual(tasks['0'][str(common[0])]['task_done_num'], 0)
            self.assertEqual(tasks['1'][str(personal[0])]['personal'], 1)
            root = self.root(player, 'mentor')
            self.assertEqual(root['refresh_ts'], NOW)
            self.assertEqual(root['init_tasks'], [*common, *personal])
            self.assertEqual(set(root['mentor_tasks'][0]), set(common))
            self.assertEqual(set(root['mentor_tasks'][1]), set(personal))

    async def test_chuangong_invite_confirm_finish_and_stop(self):
        master = await self.player(level=62)
        student = await self.player(level=10)
        outsider = await self.player(level=10)
        with clock(p8_mentor) as now:
            await self.relate(master, student)
            rows = await self.call(master, 'mentor_try_request_chuangong', self.wire(outsider))
            self.assertEqual(self.ment(rows)['errcode'], p8_mentor.ERR_NOT_YOUR_STUDENT)
            student.actor.body.spaceno = 10002
            rows = await self.call(master, 'mentor_try_request_chuangong', self.wire(student))
            self.assertEqual(self.ment(rows)['errcode'], p8_mentor.ERR_WRONG_SPACE)
            rows = await self.call(student, 'mentor_try_request_chuangong_by_student')
            self.assertEqual(self.ment(rows)['errcode'], p8_mentor.ERR_MASTER_WRONG_SPACE)
            student.actor.body.spaceno = 10001

            # master invites, student declines
            rows = await self.call(master, 'mentor_try_request_chuangong', self.wire(student))
            ev = self.ment(rows)
            self.assertEqual((ev['event'], ev['errcode']),
                             (p8_mentor.E_APPLY_CHUANGONG_NOTIFY, 0))
            self.assertEqual(ev['data']['master_id'], self.wire(master))
            self.assertTrue(any(x['event'] == p8_mentor.E_APPLY_CHUANGONG_NOTIFY
                                and x['errcode'] == 0 for x in self.all_events(student)))
            rows = await self.call(student, 'mentor_confirm_chuangong', False, self.wire(master))
            ev = self.ment(rows)
            self.assertEqual((ev['event'], ev['errcode'], ev['data']['agree']),
                             (p8_mentor.E_APPLY_CHUANGONG_NOTIFY, 0, 0))
            self.assertTrue(any(x['event'] == p8_mentor.E_APPLY_CHUANGONG_NOTIFY
                                and x['errcode'] == p8_mentor.ERR_STUDENT_DONT_AGREE
                                for x in self.all_events(master)))

            # invite cooldown uses mentor_chuangong.invitation_cd
            rows = await self.call(master, 'mentor_try_request_chuangong', self.wire(student))
            self.assertEqual(self.ment(rows)['errcode'], p8_mentor.ERR_IN_CD)
            now[0] += 11
            t1 = now[0]
            rows = await self.call(master, 'mentor_try_request_chuangong', self.wire(student))
            self.assertEqual(self.ment(rows)['errcode'], 0)
            rows = await self.call(student, 'mentor_confirm_chuangong', True, self.wire(master))
            ev = self.ment(rows)
            self.assertEqual((ev['event'], ev['errcode'], ev['data']['agree']),
                             (p8_mentor.E_APPLY_CHUANGONG_NOTIFY, 0, 1))
            self.assertTrue(any(x['event'] == p8_mentor.E_APPLY_CHUANGONG_NOTIFY
                                and x['data'].get('confirmed') == 1
                                for x in self.all_events(master)))
            rows = await self.call(master, 'mentor_confirm_chuangong_by_master',
                                   True, self.wire(student))
            ev = self.ment(rows)
            self.assertEqual((ev['event'], ev['errcode']),
                             (p8_mentor.E_APPLY_CHUANGONG_CONFIRM_FROM_MASTER, 0))
            expected = self.tw.rows['mentor_chuangong'][1]['last_time']
            begins = self.backs(rows, 'mentor_chuangong_begin_notify')
            self.assertEqual(len(begins), 1)
            self.assertEqual(begins[0][0]['last_time'], expected)
            self.assertEqual(begins[0][0]['end_time'] - begins[0][0]['start_time'], expected)
            self.assertEqual(begins[0][0]['student_id'], self.wire(student))
            self.assertTrue(any(b[0]['last_time'] == expected
                                for b in self.backs(student.session.sent, 'mentor_chuangong_begin_notify')))
            mroot, sroot = self.root(master, 'mentor'), self.root(student, 'mentor')
            self.assertTrue(mroot['chuangonging'])
            self.assertEqual(mroot['chuangong_other_id'], self.wire(student))
            self.assertTrue(sroot['chuangonging'])
            self.assertEqual(sroot['chuangong_other_id'], self.wire(master))

            # finish after last_time
            now[0] = t1 + expected + 1
            await p8_mentor.settle_due(self.world)
            ends = self.backs(master.session.sent, 'mentor_chuangong_end_notify')
            self.assertTrue(ends)
            self.assertEqual(ends[-1][0]['reason'], b'finish')
            taoli, exp = self.tw.rows['mentor_task_data'][1]['taoli'], \
                self.tw.rows['mentor_task_data'][1]['shimen_exp']
            self.assertEqual((ends[-1][0]['taoli'], ends[-1][0]['shimen_exp']), (taoli, exp))
            self.assertTrue(any(b[0]['reason'] == b'finish'
                                for b in self.backs(student.session.sent, 'mentor_chuangong_end_notify')))
            mroot = self.root(master, 'mentor')
            self.assertFalse(mroot['chuangonging'])
            self.assertEqual(mroot['taolizhi'], taoli)
            self.assertEqual(mroot['today_add_taolizhi'], taoli)
            self.assertEqual(mroot['mentor_point'], exp)
            self.assertEqual(mroot['today_add_point'], exp)
            self.assertEqual(mroot['mentor_level'], 1)
            self.assertEqual(mroot['chuangong_info'][self.wire(student)], 1)
            self.assertFalse(self.root(student, 'mentor')['chuangonging'])
            master_events = self.all_events(master)
            self.assertTrue(any(x['event'] == p8_mentor.E_ADD_TAOLIZHI
                                and x['data']['num'] == taoli for x in master_events))
            self.assertTrue(any(x['event'] == p8_mentor.E_ADD_MENTOR_POINT
                                and x['data']['delta'] == exp for x in master_events))
            self.assertTrue(any(x['event'] == p8_mentor.E_MENTOR_LEVEL_UP
                                and x['data']['level'] == 1 for x in master_events))

            # start again and stop early: no reward
            now[0] = t1 + 120
            t2 = now[0]
            rows = await self.call(master, 'mentor_try_request_chuangong', self.wire(student))
            self.assertEqual(self.ment(rows)['errcode'], 0)
            rows = await self.call(student, 'mentor_confirm_chuangong', True, self.wire(master))
            self.assertEqual(self.ment(rows)['errcode'], 0)
            rows = await self.call(master, 'mentor_confirm_chuangong_by_master',
                                   True, self.wire(student))
            self.assertEqual(self.ment(rows)['errcode'], 0)
            now[0] = t2 + 5
            rows = await self.call(master, 'mentor_stop_chuangong')
            ev = self.ment(rows)
            self.assertEqual((ev['event'], ev['errcode'], ev['data']['reason']),
                             (p8_mentor.E_APPLY_CHUANGONG_CONFIRM_FROM_MASTER, 0, b'stop'))
            stops = self.backs(student.session.sent, 'mentor_chuangong_end_notify')
            self.assertEqual(stops[-1][0]['reason'], b'stop')
            self.assertEqual(stops[-1][0]['taoli'], 0)
            self.assertEqual(self.root(master, 'mentor')['taolizhi'], taoli)
            self.assertFalse(self.root(master, 'mentor')['chuangonging'])
            rows = await self.call(master, 'mentor_stop_chuangong')
            self.assertEqual(self.ment(rows)['errcode'], p8_mentor.ERR_NOT_IN_RELATION)

            # student initiates; master agrees first, student confirms
            now[0] = t2 + 120
            t3 = now[0]
            rows = await self.call(student, 'mentor_try_request_chuangong_by_student')
            ev = self.ment(rows)
            self.assertEqual((ev['event'], ev['errcode']),
                             (p8_mentor.E_APPLY_CHUANGONG_NOTIFY_FROM_STUDENT, 0))
            self.assertTrue(any(x['event'] == p8_mentor.E_APPLY_CHUANGONG_NOTIFY_FROM_STUDENT
                                for x in self.all_events(master)))
            rows = await self.call(master, 'mentor_confirm_chuangong_by_master',
                                   True, self.wire(student))
            ev = self.ment(rows)
            self.assertEqual((ev['event'], ev['errcode']), (p8_mentor.E_APPLY_CHUANGONG_CONFIRM_FROM_MASTER, 0))
            self.assertEqual(ev['data'].get('waiting_student'), 1)
            rows = await self.call(student, 'mentor_confirm_chuangong', True, self.wire(master))
            # the last confirmer first answers the notify(35) then sees the begin(48)
            self.assertEqual([e['event'] for e in self.events(rows)],
                             [p8_mentor.E_APPLY_CHUANGONG_NOTIFY,
                              p8_mentor.E_APPLY_CHUANGONG_CONFIRM_FROM_MASTER])
            self.assertTrue(self.root(master, 'mentor')['chuangonging'])
            self.assertEqual(self.root(master, 'mentor')['chuangong_time'], t3)
            now[0] = t3 + expected + 1
            await p8_mentor.settle_due(self.world)
            self.assertEqual(self.root(master, 'mentor')['taolizhi'], taoli * 2)

            # unrelated player cannot start or confirm
            rows = await self.call(outsider, 'mentor_confirm_chuangong_by_master',
                                   True, self.wire(student))
            self.assertEqual(self.ment(rows)['errcode'], p8_mentor.ERR_NOT_YOUR_STUDENT)
            rows = await self.call(outsider, 'mentor_try_request_chuangong_by_student')
            self.assertEqual(self.ment(rows)['errcode'], p8_mentor.ERR_NOT_STUDENT)

    async def test_chuangong_effect_unlock_equip_and_stuff_errors(self):
        player = await self.player(level=62)
        with clock(p8_mentor):
            for bad in (204016, 'x', 999999):
                rows = await self.call(player, 'mentor_unlock_chuangong_effect', bad)
                self.assertEqual([n for n, _ in rows], ['mentor_show_errcode_tip'])
                self.assertEqual(rows[0][1][0], p8_mentor.ERR_CANNOT_UNLOCK_CHUANGONG_EFFECT_AS_NO_STUFF)

            await self.give_stuff(player, 204016)
            rows = await self.call(player, 'mentor_unlock_chuangong_effect', 204016)
            self.assertEqual([n for n, _ in rows],
                             ['mentor_equip_chuangong_effect_back', 'mentor_show_errcode_tip'])
            self.assertEqual(rows[0][1], [])
            self.assertEqual(rows[1][1][0], p8_mentor.MSG_UNLOCK_CHUANGONG_EFFECT_SUCCESS)
            self.assertEqual(self.root(player, 'mentor')['unlock_effects'], {1: 1})
            self.assertNotIn('aaaaaaaaaaaaaaaaaaaaaaaa',
                             self.root(player, 'mentor_stuffs_data'))
            rows = await self.call(player, 'mentor_unlock_chuangong_effect', 204016)
            self.assertEqual(rows[0][1][0], p8_mentor.ERR_CANNOT_UNLOCK_CHUANGONG_EFFECT_AS_ALREADY_UNLOCK)

            for bad in (2, 99, 'x'):
                rows = await self.call(player, 'mentor_equip_chuangong_effect', bad, 0)
                self.assertEqual([n for n, _ in rows], ['mentor_show_errcode_tip'])
                self.assertEqual(rows[0][1][0],
                                 p8_mentor.ERR_CANNOT_EQUIP_CHUANGONG_EFFECT_AS_LOCKED)
            rows = await self.call(player, 'mentor_equip_chuangong_effect', 1, 0)
            self.assertEqual([n for n, _ in rows],
                             ['mentor_equip_chuangong_effect_back', 'mentor_show_errcode_tip'])
            self.assertEqual(rows[1][1][0], p8_mentor.MSG_EQUIP_CHUANGONG_EFFECT_SUCCESS)
            root = self.root(player, 'mentor')
            self.assertEqual((root['equip_effect'], root['effect_ts']), (1, NOW))
            rows = await self.call(player, 'mentor_equip_chuangong_effect', 0, 0)
            self.assertEqual(rows[1][1][0], p8_mentor.MSG_UNEQUIP_CHUANGONG_EFFECT_SUCCESS)
            self.assertEqual(self.root(player, 'mentor')['equip_effect'], 0)

    async def test_mentor_skill_load_unload_use(self):
        master = await self.player(level=62)
        student = await self.player(level=10)
        outsider = await self.player(level=10)
        with clock(p8_mentor):
            await self.relate(master, student)
            rows = await self.call(student, 'rpc_mentor_skill_load', 1)
            self.assertEqual(rows, [('rpc_mentor_skill_load', [0, [1]])])
            self.assertEqual(self.root(student, 'mentor_skill_data')['slot'], [1])
            rows = await self.call(student, 'rpc_mentor_skill_load', 1)
            self.assertEqual(rows[0][1][0], p8_mentor.ERR_NOT_AVAILABLE)
            rows = await self.call(student, 'rpc_mentor_skill_load', 4)
            self.assertEqual(rows[0][1][0], p8_mentor.ERR_WRONG_RELATION)
            rows = await self.call(student, 'rpc_mentor_skill_load', 99)
            self.assertEqual(rows[0][1][0], p8_mentor.ERR_INVALID_CMD)
            rows = await self.call(student, 'rpc_mentor_skill_load', True)
            self.assertEqual(rows[0][1][0], p8_mentor.ERR_INVALID_CMD)
            rows = await self.call(outsider, 'rpc_mentor_skill_load', 1)
            self.assertEqual(rows[0][1][0], p8_mentor.ERR_WRONG_RELATION)

            rows = await self.call(master, 'rpc_mentor_skill_load', 4)
            self.assertEqual(rows, [('rpc_mentor_skill_load', [0, [4]])])
            cd = self.tw.rows['mentor_skills'][4]['cd']
            rows = await self.call(master, 'rpc_mentor_skill_use', 4, self.wire(student), 0)
            self.assertEqual(rows, [('rpc_mentor_skill_use', [0, [4]])])
            self.assertEqual(self.root(master, 'mentor_skill_data')['skills_cd'][4], NOW + cd)
            rows = await self.call(master, 'rpc_mentor_skill_use', 4, self.wire(student), 0)
            self.assertEqual(rows[0][1][0], p8_mentor.ERR_IN_CD)
            rows = await self.call(master, 'rpc_mentor_skill_use', 4, self.wire(outsider), 0)
            self.assertEqual(rows[0][1][0], p8_mentor.ERR_WRONG_RELATION)
            rows = await self.call(master, 'rpc_mentor_skill_use', 1, self.wire(student), 0)
            self.assertEqual(rows[0][1][0], p8_mentor.ERR_NOT_AVAILABLE)
            rows = await self.call(master, 'rpc_mentor_skill_use', 99, self.wire(student), 0)
            self.assertEqual(rows[0][1][0], p8_mentor.ERR_INVALID_CMD)
            rows = await self.call(master, 'rpc_mentor_skill_use', 4, self.wire(master), 0)
            self.assertEqual(rows[0][1][0], p8_mentor.ERR_TARGET_NOT_LOCAL)

            rows = await self.call(master, 'rpc_mentor_skill_unload', 4)
            self.assertEqual(rows, [('rpc_mentor_skill_unload', [0, [4]])])
            self.assertEqual(self.root(master, 'mentor_skill_data')['slot'], [])
            rows = await self.call(master, 'rpc_mentor_skill_unload', 4)
            self.assertEqual(rows[0][1][0], p8_mentor.ERR_NOT_AVAILABLE)

    async def test_graduation_requirements_and_delete_relation(self):
        gate = await self.player(level=62)
        short = await self.player(level=10, max_xiuwei=8000)
        lean = await self.player(level=115, max_xiuwei=100)
        master = await self.player(level=62)
        student = await self.player(level=115, max_xiuwei=8000)
        basic = self.tw.rows['mentor_basic'][1]
        with clock(p8_mentor):
            # level gate: the only active student is below graduate_level
            await self.relate(gate, short)
            rows = await self.call(gate, 'mentor_begin_out_of_mentor')
            self.assertEqual(self.ment(rows)['errcode'],
                             p8_mentor.ERR_CANNOT_BEGIN_OUT_TASK_AS_LEVEL_IS_NOT_ENOUGH)
            await self.relate(master, student)
            rows = await self.call(master, 'mentor_begin_out_of_mentor')
            self.assertEqual(self.ment(rows)['errcode'], 0)
            ev = self.ment(rows)
            self.assertEqual((ev['event'], ev['errcode']), (p8_mentor.E_OUT_OF_MENTOR, 0))
            self.assertEqual(ev['data']['title'], basic['graduate_title'])
            mroot, sroot = self.root(master, 'mentor'), self.root(student, 'mentor')
            self.assertEqual(mroot['my_students'][self.wire(student)], 1)
            self.assertEqual(mroot['active_student_count'], 0)
            self.assertEqual(mroot['out_time'], NOW)
            self.assertEqual(sroot['my_master'], b'')
            self.assertEqual(sroot['is_graduated'], 1)
            self.assertTrue(any(x['event'] == p8_mentor.E_OUT_OF_MENTOR
                                and x['errcode'] == 0 for x in self.all_events(student)))

            lone = await self.player(level=62)
            rows = await self.call(lone, 'mentor_begin_out_of_mentor')
            self.assertEqual(self.ment(rows)['errcode'], p8_mentor.ERR_NOT_IN_RELATION)

            # xiuwei gate: give lean a master and try to graduate
            master2 = await self.player(level=62)
            await self.relate(master2, lean)
            rows = await self.call(master2, 'mentor_begin_out_of_mentor')
            self.assertEqual(self.ment(rows)['errcode'],
                             p8_mentor.ERR_CANNOT_BEGIN_OUT_TASK_AS_LEVEL_IS_NOT_ENOUGH)

    async def test_delete_relation_request_abort_confirm_and_costs(self):
        master = await self.player(level=62, silver=1500)
        student = await self.player(level=10)
        outsider = await self.player(level=10)
        basic = self.tw.rows['mentor_basic'][1]
        with clock(p8_mentor):
            await self.relate(master, student)
            rows = await self.call(master, 'mentor_request_delete_relation',
                                   self.wire(outsider), False)
            self.assertEqual(self.ment(rows)['errcode'], p8_mentor.ERR_NOT_IN_RELATION)
            rows = await self.call(master, 'mentor_request_delete_relation',
                                   self.wire(student), True)
            ev = self.ment(rows)
            self.assertEqual((ev['event'], ev['errcode']), (p8_mentor.E_DELETE_RELATION_REQUEST, 0))
            fee = basic['break_up_silver']
            self.assertEqual(ev['data']['cost'], fee)
            self.assertEqual(self.base(master)['silver'], 1500 - fee)
            self.assertEqual(self.root(student, 'mentor')['delete_request'][self.wire(master)], 1)
            self.assertTrue(any(x['event'] == p8_mentor.E_DELETE_RELATION_REQUEST
                                for x in self.all_events(student)))
            rows = await self.call(master, 'mentor_request_delete_relation',
                                   self.wire(student), False)
            self.assertEqual(self.ment(rows)['errcode'], p8_mentor.ERR_TOO_MUCH_REQUEST)

            # requester aborts: money is refunded and the target's request clears
            rows = await self.call(master, 'mentor_abort_delete_relation_request',
                                   self.wire(student))
            ev = self.ment(rows)
            self.assertEqual((ev['event'], ev['errcode']), (p8_mentor.E_ABORT_DELETE_REQUEST, 0))
            self.assertEqual(self.base(master)['silver'], 1500)
            self.assertNotIn(self.wire(master), self.root(student, 'mentor')['delete_request'])
            self.assertTrue(any(x['event'] == p8_mentor.E_ABORT_DELETE_REQUEST
                                for x in self.all_events(student)))
            rows = await self.call(master, 'mentor_abort_delete_relation_request',
                                   self.wire(student))
            self.assertEqual(self.ment(rows)['errcode'], p8_mentor.ERR_NO_SUCH_REQUEST)

            # pending check refused without money; confirm deletes the relation
            rows = await self.call(master, 'mentor_request_delete_relation',
                                   self.wire(student), False)
            ev = self.ment(rows)
            self.assertEqual((ev['event'], ev['errcode']), (p8_mentor.E_DELETE_RELATION_REQUEST, 0))
            self.assertEqual(ev['data']['cost'], 0)
            rows = await self.call(student, 'mentor_confirm_delete_relation_request',
                                   self.wire(master))
            ev = self.ment(rows)
            self.assertEqual((ev['event'], ev['errcode']), (p8_mentor.E_MODIFY_RELATION_NOTIFY, 0))
            self.assertEqual(ev['data']['relation_cmd'], p8_mentor.DELETE_RELATION_CMD)
            self.assertNotIn(self.wire(student), self.root(master, 'mentor')['my_students'])
            self.assertEqual(self.root(student, 'mentor')['my_master'], b'')
            self.assertEqual(self.root(master, 'mentor')['delete_relation_ts'], NOW)
            self.assertIn(self.wire(student), self.root(master, 'mentor')['del_members_this_week'])
            self.assertIn(self.wire(master), self.root(student, 'mentor')['del_members_this_week'])
            self.assertTrue(any(x['event'] == p8_mentor.E_MODIFY_RELATION_NOTIFY
                                and x['data']['relation_cmd'] == p8_mentor.DELETE_RELATION_CMD
                                for x in self.all_events(master)))
            rows = await self.call(student, 'mentor_confirm_delete_relation_request',
                                   self.wire(master))
            self.assertEqual(self.ment(rows)['errcode'], p8_mentor.ERR_NO_SUCH_REQUEST)

            # break_up_cd blocks another delete request within the cooldown
            await self.relate(master, student)
            rows = await self.call(master, 'mentor_request_delete_relation',
                                   self.wire(student), False)
            self.assertEqual(self.ment(rows)['errcode'], p8_mentor.ERR_IN_CD)

            # weekly cap and insufficient money
            poor = await self.player(level=62, silver=fee - 1)
            pupil = await self.player(level=10)
            await self.relate(poor, pupil)
            rows = await self.call(poor, 'mentor_request_delete_relation',
                                   self.wire(pupil), True)
            self.assertEqual(self.ment(rows)['errcode'], p8_mentor.ERR_NOT_ENOUGH_MONEY)
            self.assertEqual(self.base(poor)['silver'], fee - 1)
            cap = basic['break_limit_per_week']
            def capped(doc):
                doc['mentor']['del_members_this_week'] = [
                    bytes([i]) * 12 for i in range(1, cap + 1)]
                return b'test:capped'
            await self.change(poor, capped, 'test:capped')
            rows = await self.call(poor, 'mentor_request_delete_relation',
                                   self.wire(pupil), False)
            self.assertEqual(self.ment(rows)['errcode'],
                             p8_mentor.ERR_DELETE_RELATION_TOO_MUCH_THIS_WEEK)


class JieyiFlow(SocialCase):
    async def test_person_team_and_legacy_recruit_survive_cold_start(self):
        leader, mate, poster = await self.player(level=62), await self.player(level=34), await self.player(level=34)
        with clock(p8_jieyi):
            jid = await self.create(leader)
            await self.add_member(leader, [leader], mate)
            args = ([], [9, 115], 0, [], [0, 999999], [], [], '招賢納士')
            entry = self.jie(await self.call(leader, 'jieyi_recruit_create', *args))
            rid = self.text(entry['data']['recruit_id'])
            for player, flag in ((leader, 2), (poster, 1)):
                ev = self.jie(await self.call(player, 'jieyi_recruit_new_publish', flag, 1, '招募', 1))
                self.assertEqual(ev['errcode'], 0)
            leader, mate, poster = await self.cold_start(leader, mate, poster)
            for flag, key in ((1, self.wire(poster)), (2, jid.encode())):
                rows = await self.call(mate, 'jieyi_recruit_new_get_info', flag, 0, 0, 0, 0, '', 0, 0)
                self.assertEqual([row['key'] for row in self.jie(rows)['data']['list']], [key])
            rows = await self.call(poster, 'jieyi_recruit_find', [], [1, 200], [0, 999999], [], [])
            self.assertIn(rid, self.jie(rows)['data'])
            ev = self.jie(await self.call(leader, 'jieyi_recruit_new_publish', 2, 1, '重發', 1))
            self.assertEqual(ev['errcode'], p8_jieyi.ERR_REPUBLISH)
            ev = self.jie(await self.call(leader, 'jieyi_recruit_new_delete'))
            self.assertEqual(ev['errcode'], 0)
            (mate,) = await self.cold_start(mate)
            rows = await self.call(mate, 'jieyi_recruit_new_get_info', 2, 0, 0, 0, 0, '', 0, 0)
            self.assertEqual(self.jie(rows)['data']['total'], 0)
            self.assertEqual(p8_jieyi._state(self.world).by_member[mate.session.char.id], jid)

    async def create(self, leader):
        rows = await self.call(leader, 'jieyi_create_team')
        ev = self.jie(rows)
        self.assertEqual((ev['event'], ev['errcode']), (p8_jieyi.EVENT_CREATE_TEAM, 0))
        return self.root(leader)['jid']

    async def add_member(self, leader, members, target):
        leader.combat = SimpleNamespace(target=self.wire(target))
        rows = await self.call(leader, 'jieyi_invite')
        leader.combat.target = b''
        ev = self.jie(rows)
        self.assertEqual((ev['event'], ev['errcode']), (p8_jieyi.EVENT_INVITE_VOTE, 0))
        self.assertEqual(ev['data']['pid'], self.wire(target))
        if ev['data']['need_vote'] == 1:
            for member in members:
                if member is leader:
                    continue
                rows = await self.call(member, 'jieyi_invite_vote_reply', 1)
                self.assertEqual(self.jie(rows)['errcode'], 0)
        rows = await self.call(target, 'jieyi_vote_reply', 1)
        ev = self.jie(rows)
        self.assertEqual((ev['event'], ev['errcode']), (p8_jieyi.EVENT_VOTE, 0))
        members.append(target)
        return ev

    async def test_create_pull_modify_name_and_refusals(self):
        a = await self.player(level=62, silver=600)
        b = await self.player(level=34)
        config = self.tw.rows['jieyi_config'][1]
        with clock(p8_jieyi):
            rows = await self.call(a, 'jieyi_create_team')
            ev = self.jie(rows)
            self.assertEqual((ev['event'], ev['errcode'], ev['is_self']), (1, 0, 1))
            jid = self.root(a)['jid']
            self.assertTrue(jid)
            data = ev['data']
            self.assertEqual(data['jid'], jid.encode())
            self.assertEqual(data['leader'], self.wire(a))
            self.assertEqual(data['members'][self.wire(a).decode()]['name'],
                             b'\xe4\xbf\xa0\xe5\xae\xa21001')
            self.assertEqual(data['create_time'], NOW)
            root = self.root(a)
            self.assertEqual(root['leader'], self.wire(a))
            self.assertEqual(root['hostnum'], HOST)
            self.assertEqual(set(root['members']), {self.wire(a)})
            self.assertEqual(root['tree_info'], {'pos': [], 'spaceno': -1})
            rows = await self.call(a, 'jieyi_create_team')
            self.assertEqual(self.jie(rows)['errcode'], p8_jieyi.E_ALREADY_IN_JIEYI)
            rows = await self.call(b, 'pull_jieyi_data', jid)
            ev = self.jie(rows)
            self.assertEqual((ev['event'], ev['errcode'], ev['is_self']),
                             (p8_jieyi.EVENT_GET_DATA, 0, 0))
            self.assertEqual(ev['data']['jid'], jid.encode())
            self.assertEqual(ev['data']['leader'], self.wire(a))
            for bad in ('not-a-jid', '', 12, b''):
                rows = await self.call(b, 'pull_jieyi_data', bad)
                self.assertEqual(self.jie(rows)['errcode'], p8_jieyi.E_PULL_DATA_HAS_NO_JID, bad)

            rows = await self.call(a, 'jieyi_modify_team_name', '江湖義氣')
            ev = self.jie(rows)
            self.assertEqual((ev['event'], ev['errcode']), (p8_jieyi.EVENT_MODIFY_NAME, 0))
            self.assertEqual(ev['data']['team_name'], '江湖義氣'.encode())
            self.assertEqual(ev['data']['fee'], config['change_name_fee'])
            self.assertEqual(self.base(a)['silver'], 600 - config['change_name_fee'])
            self.assertEqual(self.root(a)['team_name'], '江湖義氣')
            self.assertEqual(self.root(a)['name_modify_times'], 1)
            for bad in ('', '   ', '名' * 21, 'bad\x01name', None):
                rows = await self.call(a, 'jieyi_modify_team_name', bad)
                self.assertEqual(self.jie(rows)['errcode'], p8_jieyi.E_MSG_SENSITIVE, bad)
            rows = await self.call(a, 'jieyi_modify_team_name', '破產')
            self.assertEqual(self.jie(rows)['errcode'], p8_jieyi.E_MODIFY_NAME_MONEY_NOT_ENOUGH)
            rows = await self.call(b, 'jieyi_modify_team_name', '無隊')
            self.assertEqual(self.jie(rows)['errcode'], p8_jieyi.E_NOT_IN_JIEYI_TEAM)
            # a non-leader cannot rename or invite
            a.combat = SimpleNamespace(target=self.wire(b))
            rows = await self.call(a, 'jieyi_invite')
            self.assertEqual(self.jie(rows)['errcode'], 0)
            rows = await self.call(b, 'jieyi_vote_reply', 1)
            self.assertEqual(self.jie(rows)['errcode'], 0)
            rows = await self.call(b, 'jieyi_modify_team_name', '改名')
            self.assertEqual(self.jie(rows)['errcode'], p8_jieyi.E_ONLY_LEADER_MODIFY_NAME)
            rows = await self.call(b, 'jieyi_invite')
            self.assertEqual(self.jie(rows)['errcode'], p8_jieyi.E_INVITE_MUST_TEAM_LEADER)
            rows = await self.call(b, 'jieyi_create_team')
            self.assertEqual(self.jie(rows)['errcode'], p8_jieyi.E_ALREADY_IN_JIEYI)

    async def test_invite_vote_join_decline_and_capacity(self):
        a = await self.player(level=62)
        b = await self.player(level=34)
        c = await self.player(level=34)
        with clock(p8_jieyi):
            jid = await self.create(a)
            rows = await self.call(b, 'jieyi_invite')
            self.assertEqual(self.jie(rows)['errcode'], p8_jieyi.E_INVITE_MUST_IN_TEAM)

            rows = await self.call(a, 'jieyi_invite')
            self.assertEqual(self.jie(rows)['errcode'], p8_jieyi.E_INVITE_HAS_NO_NEW)
            a.combat = SimpleNamespace(target=self.wire(b))
            rows = await self.call(a, 'jieyi_invite')
            ev = self.jie(rows)
            self.assertEqual((ev['event'], ev['errcode']), (p8_jieyi.EVENT_INVITE_VOTE, 0))
            self.assertEqual((ev['data']['need_vote'], ev['data']['result']), (0, 1))
            self.assertEqual(ev['data']['pid'], self.wire(b))
            invites = [x for x in self.all_events(b, 'rpc_jieyi_event')
                       if x['event'] == p8_jieyi.EVENT_INVITE]
            self.assertEqual(len(invites), 1)
            self.assertEqual(invites[0]['data']['jid'], jid.encode())
            self.assertEqual(invites[0]['data']['leader'], self.wire(a))
            # Invalid votes must neither consume the invitation nor mean consent.
            for value in ('²'.encode(), '1' * 5000, {}, [1]):
                rows = await self.call(b, 'jieyi_vote_reply', value)
                self.assertEqual(self.jie(rows)['errcode'], p8_jieyi.E_JIEYI_TEAM_ERR)
                self.assertEqual(self.root(b)['jid'], '')
            # b declines; the invite disappears and a second reply has nothing to answer
            rows = await self.call(b, 'jieyi_vote_reply', 0)
            ev = self.jie(rows)
            self.assertEqual((ev['event'], ev['errcode'], ev['data']['vote']),
                             (p8_jieyi.EVENT_VOTE, 0, 0))
            self.assertEqual(self.root(b)['jid'], '')
            rows = await self.call(b, 'jieyi_vote_reply', 1)
            self.assertEqual(self.jie(rows)['errcode'], p8_jieyi.E_NOT_IN_JIEYI_TEAM)

            rows = await self.call(a, 'jieyi_invite')
            self.assertEqual(self.jie(rows)['errcode'], 0)
            rows = await self.call(b, 'jieyi_vote_reply', 1)
            ev = self.jie(rows)
            self.assertEqual((ev['event'], ev['errcode']), (p8_jieyi.EVENT_VOTE, 0))
            self.assertEqual(ev['data']['pid'], self.wire(b))
            self.assertEqual(set(ev['data']['members']), {self.wire(a), self.wire(b)})
            self.assertEqual(self.root(b)['jid'], jid)
            self.assertEqual(set(self.root(a)['members']), {self.wire(a), self.wire(b)})
            self.assertTrue(any(x['event'] == p8_jieyi.EVENT_VOTE
                                for x in self.all_events(a, 'rpc_jieyi_event')))
            rows = await self.call(b, 'jieyi_vote_reply', 1)
            self.assertEqual(self.jie(rows)['errcode'], p8_jieyi.E_ALREADY_IN_JIEYI)

            # multi-member invite goes through a vote; decline aborts it
            a.combat.target = self.wire(c)
            rows = await self.call(a, 'jieyi_invite')
            ev = self.jie(rows)
            self.assertEqual((ev['data']['need_vote'], ev['data']['result']), (1, 0))
            self.assertEqual(ev['data']['votes'], {self.wire(a).decode(): 1})
            self.assertTrue(any(x['event'] == p8_jieyi.EVENT_INVITE_VOTE
                                for x in self.all_events(b, 'rpc_jieyi_event')))
            rows = await self.call(b, 'jieyi_invite_vote_reply', 0)
            ev = self.jie(rows)
            self.assertEqual((ev['event'], ev['errcode'], ev['data']['opt'], ev['data']['result']),
                             (p8_jieyi.EVENT_INVITE_VOTE, 0, 0, 0))
            self.assertFalse(any(x['event'] == p8_jieyi.EVENT_INVITE
                                 for x in self.all_events(c, 'rpc_jieyi_event')))
            rows = await self.call(b, 'jieyi_invite_vote_reply', 1)
            self.assertEqual(self.jie(rows)['errcode'], p8_jieyi.E_INVITE_HAS_NO_NEW)

            rows = await self.call(a, 'jieyi_invite')
            self.assertEqual(self.jie(rows)['errcode'], 0)
            rows = await self.call(b, 'jieyi_invite_vote_reply', 1)
            ev = self.jie(rows)
            self.assertEqual((ev['event'], ev['errcode'], ev['data']['result']),
                             (p8_jieyi.EVENT_INVITE_VOTE, 0, 1))
            self.assertEqual(ev['data']['votes'], {self.wire(a).decode(): 1,
                                                   self.wire(b).decode(): 1})
            invites = [x for x in self.all_events(c, 'rpc_jieyi_event')
                       if x['event'] == p8_jieyi.EVENT_INVITE]
            self.assertEqual(len(invites), 1)
            rows = await self.call(c, 'jieyi_vote_reply', 1)
            ev = self.jie(rows)
            self.assertEqual((ev['event'], ev['errcode']), (p8_jieyi.EVENT_VOTE, 0))
            self.assertEqual(set(ev['data']['members']),
                             {self.wire(a), self.wire(b), self.wire(c)})
            self.assertEqual(set(self.root(c)['members']),
                             {self.wire(a), self.wire(b), self.wire(c)})

            # fill to the jieyi_score capacity, then the next invite is refused
            capacity = self.tw.rows['jieyi_score'][1]['max_member']
            members = [a, b, c]
            while len(members) < capacity:
                extra = await self.player(level=34)
                await self.add_member(a, members, extra)
            self.assertEqual(len(self.root(a)['members']), capacity)
            late = await self.player(level=34)
            rows = await self.call(a, 'jieyi_invite')
            self.assertEqual(self.jie(rows)['errcode'], p8_jieyi.E_TOO_MANY_PLAYER)
            # no candidate in reach
            far = await self.player(level=10, spaceno=20002)
            rows = await self.call(a, 'jieyi_invite')
            self.assertEqual(self.jie(rows)['errcode'], p8_jieyi.E_TOO_MANY_PLAYER)

    async def test_target_is_never_replaced_and_pending_vote_is_cleared_on_restart(self):
        a, b, c = [await self.player(level=62) for _ in range(3)]
        low = await self.player(level=33)
        with clock(p8_jieyi):
            jid = await self.create(a)
            a.combat = SimpleNamespace(target=self.wire(low))
            self.assertEqual(self.jie(await self.call(a, 'jieyi_invite'))['errcode'],
                             p8_jieyi.E_INVITE_NOT_ENOUGH_LEVEL)
            a.combat.target = self.wire(c)
            c.actor.body.position = self.tw.get('scene_info', 5)['entrance']
            self.assertEqual(self.jie(await self.call(a, 'jieyi_invite'))['errcode'],
                             p8_jieyi.E_INVITE_NOT_AROUND)
            self.assertFalse(self.all_events(b, 'rpc_jieyi_event'))
            c.actor.body.position = a.actor.body.position
            await self.add_member(a, [a], c)
            a.combat.target = self.wire(b)
            self.assertEqual(self.jie(await self.call(a, 'jieyi_invite'))['data']['need_vote'], 1)
            self.assertIn(jid, p8_jieyi._state(self.world).invite_vote)
            a, b, c = await self.cold_start(a, b, c)
            self.assertEqual(self.jie(await self.call(c, 'jieyi_invite_vote_reply', 1))['errcode'],
                             p8_jieyi.E_INVITE_HAS_NO_NEW)
            self.assertFalse(self.root(b)['jid'])
            self.assertEqual(self.root(a)['jid'], jid)

    async def test_demise_kick_quit_and_root_reset(self):
        a = await self.player(level=62)
        b = await self.player(level=34)
        c = await self.player(level=34)
        with clock(p8_jieyi):
            jid = await self.create(a)
            members = [a]
            await self.add_member(a, members, b)
            await self.add_member(a, members, c)
            rows = await self.call(b, 'jieyi_demise_leader', self.wire(c))
            self.assertEqual(self.jie(rows)['errcode'], p8_jieyi.E_ONLY_LEADER_CAN_DEMISE)
            rows = await self.call(a, 'jieyi_demise_leader', self.wire(a))
            self.assertEqual(self.jie(rows)['errcode'], p8_jieyi.E_DEMISE_PLAYER_MUST_IN_TEAM)
            d = await self.player(level=34)
            rows = await self.call(a, 'jieyi_demise_leader', self.wire(d))
            self.assertEqual(self.jie(rows)['errcode'], p8_jieyi.E_DEMISE_PLAYER_MUST_IN_TEAM)
            rows = await self.call(a, 'jieyi_demise_leader', self.wire(b))
            ev = self.jie(rows)
            self.assertEqual((ev['event'], ev['errcode']), (p8_jieyi.EVENT_DEMISE, 0))
            self.assertEqual(ev['data']['new_leader'], self.wire(b))
            self.assertEqual(self.root(a)['leader'], self.wire(b))
            self.assertEqual(self.root(b)['leader'], self.wire(b))
            self.assertEqual(self.root(c)['leader'], self.wire(b))

            rows = await self.call(a, 'jieyi_kick_player', self.wire(c))
            self.assertEqual(self.jie(rows)['errcode'], p8_jieyi.E_ONLY_LEADER_KICK_PLAYER)
            for bad in (self.wire(b), self.wire(d), 'bad'):
                rows = await self.call(b, 'jieyi_kick_player', bad)
                self.assertEqual(self.jie(rows)['errcode'], p8_jieyi.E_KICK_PLAYER_MUST_IN_TEAM, bad)
            rows = await self.call(b, 'jieyi_kick_player', self.wire(c))
            ev = self.jie(rows)
            self.assertEqual((ev['event'], ev['errcode'], ev['data']['be_kick']),
                             (p8_jieyi.EVENT_KICK_PLAYER, 0, 0))
            self.assertEqual(ev['data']['kick_pid'], self.wire(c))
            kicked = [x for x in self.all_events(c, 'rpc_jieyi_event')
                      if x['event'] == p8_jieyi.EVENT_KICK_PLAYER]
            self.assertEqual(kicked[-1]['data']['be_kick'], 1)
            self.assertEqual(self.root(c), self.default_root('jieyi_data'))
            self.assertEqual(set(self.root(a)['members']), {self.wire(a), self.wire(b)})
            self.assertEqual(set(self.root(b)['members']), {self.wire(a), self.wire(b)})

            rows = await self.call(b, 'jieyi_quit')
            ev = self.jie(rows)
            self.assertEqual((ev['event'], ev['errcode']), (p8_jieyi.EVENT_QUIT, 0))
            self.assertEqual((ev['data']['quit'], ev['data']['need_disband']), (1, 0))
            self.assertEqual(ev['data']['new_leader'], self.wire(a))
            self.assertEqual(self.root(a)['leader'], self.wire(a))
            self.assertEqual(set(self.root(a)['members']), {self.wire(a)})
            self.assertEqual(self.root(b), self.default_root('jieyi_data'))
            left = [x for x in self.all_events(a, 'rpc_jieyi_event')
                    if x['event'] == p8_jieyi.EVENT_QUIT]
            self.assertEqual(left[-1]['data']['quit'], 0)

            rows = await self.call(a, 'jieyi_quit')
            ev = self.jie(rows)
            self.assertEqual((ev['data']['quit'], ev['data']['need_disband']), (1, 1))
            self.assertEqual(self.root(a), self.default_root('jieyi_data'))
            rows = await self.call(a, 'pull_jieyi_data', jid)
            self.assertEqual(self.jie(rows)['errcode'], p8_jieyi.E_PULL_DATA_HAS_NO_JID)
            rows = await self.call(a, 'jieyi_quit')
            self.assertEqual(self.jie(rows)['errcode'], p8_jieyi.E_NOT_IN_JIEYI_TEAM)

    async def test_tree_watering_letter_and_get_tree_cd(self):
        a = await self.player(level=62)
        b = await self.player(level=34)
        config = self.tw.rows['jieyi_config'][1]
        with clock(p8_jieyi) as now:
            jid = await self.create(a)
            members = [a]
            await self.add_member(a, members, b)
            for name in ('jieyi_watering', 'jieyi_get_letter'):
                rows = await self.call(a, name)
                self.assertEqual(self.jie(rows)['errcode'], p8_jieyi.E_NO_JIEYI_TREE)
            rows = await self.call(b, 'jieyi_get_seed')
            self.assertEqual(self.jie(rows)['errcode'], p8_jieyi.E_ONLY_LEADER_GET_SEED)

            before = copy.deepcopy(p8_jieyi._state(self.world).teams[jid])
            before_roots = [self.root(player) for player in (a, b)]
            rows = await self.call(a, 'jieyi_get_seed')
            ev = self.jie(rows)
            self.assertEqual((ev['event'], ev['errcode']),
                             (p8_jieyi.EVENT_GET_SEED, p8_jieyi.E_JIEYI_TEAM_ERR))
            self.assertEqual(p8_jieyi._state(self.world).teams[jid], before)
            self.assertEqual([self.root(player) for player in (a, b)], before_roots)
            self.assertIn(('gameplay', 'jieyi_get_seed',
                           'seed_requires_catalog'),
                          self.world.app.gaps.records)
            for player in (a, b):
                self.assertFalse([x for x in self.all_events(player, 'rpc_jieyi_event')
                                  if x['event'] == p8_jieyi.EVENT_PLANT_TREE])

            # Exercise maintenance of an existing tree on a real archived
            # scene/position; get_seed must never invent this state.
            tree = {'pos': list(self.tw.rows['scene_info'][74]['entrance']), 'spaceno': 74}
            p8_jieyi._state(self.world).teams[jid]['tree_info'] = copy.deepcopy(tree)
            rows = await self.call(a, 'jieyi_get_seed')
            self.assertEqual(self.jie(rows)['errcode'], p8_jieyi.E_HAS_TREE)

            rows = await self.call(a, 'jieyi_get_letter')
            self.assertEqual(self.jie(rows)['errcode'], p8_jieyi.E_LETTER_NOT_WATERING_ENOUGH)
            for count in range(1, config['water_times'] + 1):
                rows = await self.call(a, 'jieyi_watering')
                ev = self.jie(rows)
                self.assertEqual((ev['event'], ev['errcode']), (p8_jieyi.EVENT_WATERING, 0))
                self.assertEqual(ev['data']['watering_num'], count)
                self.assertEqual(ev['data']['jieyi_num'], 0)
                self.assertEqual(ev['data']['add'], 0)
                expected_next = NOW + config['water_cd'] * 3600 if count == config['water_times'] else 0
                self.assertEqual(ev['data']['next_watering_time'], expected_next)
            self.assertEqual(self.root(b)['watering_num'], config['water_times'])
            self.assertEqual(self.root(b)['jieyi_num'], 0)
            rows = await self.call(b, 'jieyi_watering')
            self.assertEqual(self.jie(rows)['errcode'], p8_jieyi.E_WATERING_TOO_MANY_TIMES)

            rows = await self.call(a, 'jieyi_get_letter')
            ev = self.jie(rows)
            self.assertEqual((ev['event'], ev['errcode']), (p8_jieyi.EVENT_PICK_LETTER, 0))
            self.assertEqual(ev['data']['has_pick_letter'], 1)
            self.assertTrue(self.root(a)['has_pick_letter'])
            self.assertTrue(self.root(b)['has_pick_letter'])
            rows = await self.call(b, 'jieyi_get_letter')
            self.assertEqual(self.jie(rows)['errcode'], p8_jieyi.E_LETTER_HAS_PICK)

            # next watering cycle resets count and letter flag
            now[0] = NOW + config['water_cd'] * 3600
            rows = await self.call(b, 'jieyi_watering')
            ev = self.jie(rows)
            self.assertEqual((ev['event'], ev['errcode']), (p8_jieyi.EVENT_WATERING, 0))
            self.assertEqual(ev['data']['watering_num'], 1)
            self.assertEqual(ev['data']['next_watering_time'], 0)
            self.assertEqual(ev['data']['jieyi_num'], 0)
            self.assertFalse(self.root(a)['has_pick_letter'])

            rows = await self.call(b, 'jieyi_get_tree')
            self.assertEqual(self.jie(rows)['errcode'], p8_jieyi.E_ONLY_LEADER_PLANT_TREE)
            rows = await self.call(a, 'jieyi_get_tree')
            ev = self.jie(rows)
            self.assertEqual((ev['event'], ev['errcode']), (p8_jieyi.EVENT_GET_BACK, 0))
            self.assertEqual(ev['data']['get_tree_back_time'], now[0])
            self.assertEqual(self.root(a)['tree_info'], {'pos': [], 'spaceno': -1})
            self.assertEqual(self.root(a)['get_tree_back_time'], now[0])
            self.assertEqual(self.root(b)['tree_info'], {'pos': [], 'spaceno': -1})
            rows = await self.call(a, 'jieyi_get_tree')
            self.assertEqual(self.jie(rows)['errcode'], p8_jieyi.E_NO_JIEYI_TREE)

            # Restore an existing tree to exercise the table-derived cooldown.
            p8_jieyi._state(self.world).teams[jid]['tree_info'] = copy.deepcopy(tree)
            rows = await self.call(a, 'jieyi_get_tree')
            ev = self.jie(rows)
            self.assertEqual((ev['event'], ev['errcode']), (p8_jieyi.EVENT_GET_BACK, p8_jieyi.ERR_GET_TREE_CD))
            self.assertEqual(ev['data']['getback_cd'], config['getback_cd'])
            self.assertEqual(ev['data']['get_tree_back_time'], now[0])
            now[0] += config['getback_cd'] * 3600
            rows = await self.call(a, 'jieyi_get_tree')
            self.assertEqual(self.jie(rows)['errcode'], 0)

    async def test_skill_set_reset_and_stage_gates(self):
        a = await self.player(level=62)
        b = await self.player(level=34)
        with clock(p8_jieyi):
            jid = await self.create(a)
            members = [a]
            await self.add_member(a, members, b)
            rows = await self.call(b, 'jieyi_set_skill', 1, 1)
            self.assertEqual(self.jie(rows)['errcode'], p8_jieyi.E_SKILL_ONLY_LEADER)
            rows = await self.call(a, 'jieyi_set_skill', 99, 1)
            self.assertEqual(self.jie(rows)['errcode'], p8_jieyi.E_SKILL_STAGE_ERROR)
            rows = await self.call(a, 'jieyi_set_skill', 1, 3)
            self.assertEqual(self.jie(rows)['errcode'], p8_jieyi.E_SKILL_ID_ERROR)
            rows = await self.call(a, 'jieyi_set_skill', 2, 3)
            self.assertEqual(self.jie(rows)['errcode'], p8_jieyi.E_SKILL_STAGE_ERROR)
            rows = await self.call(a, 'jieyi_set_skill', 1, 1)
            ev = self.jie(rows)
            self.assertEqual((ev['event'], ev['errcode']), (p8_jieyi.EVENT_SET_SKILL, 0))
            self.assertEqual(ev['data']['skill_info'], {1: 1})
            self.assertEqual(self.root(a)['skill_info'], {1: 1})
            self.assertEqual(self.root(b)['skill_info'], {1: 1})
            self.assertTrue(any(x['event'] == p8_jieyi.EVENT_SET_SKILL
                                for x in self.all_events(b, 'rpc_jieyi_event')))
            rows = await self.call(a, 'jieyi_set_skill', 1, 2)
            self.assertEqual(self.jie(rows)['errcode'], p8_jieyi.E_SKILL_HAS_SET)

            rows = await self.call(b, 'jieyi_reset_skill', 1)
            self.assertEqual(self.jie(rows)['errcode'], p8_jieyi.E_SKILL_RESET_ONLY_LEADER)
            rows = await self.call(a, 'jieyi_reset_skill', 99)
            self.assertEqual(self.jie(rows)['errcode'], p8_jieyi.E_SKILL_RESET_STAGE_ERROR)
            rows = await self.call(a, 'jieyi_reset_skill', 2)
            self.assertEqual(self.jie(rows)['errcode'], p8_jieyi.E_SKILL_RESET_HAS_NOT_SET)
            rows = await self.call(a, 'jieyi_reset_skill', 1)
            ev = self.jie(rows)
            self.assertEqual((ev['event'], ev['errcode']), (p8_jieyi.EVENT_RESET_SKILL, 0))
            self.assertEqual(ev['data']['skill_info'], {})
            self.assertEqual(ev['data']['reset_times'], 1)
            self.assertEqual(self.root(a)['skill_info'], {})

            rows = await self.call(a, 'jieyi_set_skill', 1, 2)
            self.assertEqual(self.jie(rows)['errcode'], 0)
            rows = await self.call(a, 'jieyi_reset_skill', 1)
            self.assertEqual(self.jie(rows)['errcode'], p8_jieyi.E_SKILL_RESET_TIMES)

            # raise the stage threshold and check stage 2 unlocks from the table
            p8_jieyi._state(self.world).teams[jid]['jieyi_num'] = \
                self.tw.rows['jieyi_score'][2]['jieyi_num']
            rows = await self.call(a, 'jieyi_set_skill', 2, 3)
            ev = self.jie(rows)
            self.assertEqual((ev['event'], ev['errcode']), (p8_jieyi.EVENT_SET_SKILL, 0))
            self.assertEqual(ev['data']['skill_info'], {1: 2, 2: 3})

    async def test_accelerate_tasks_season_rewards_and_mount(self):
        a = await self.player(level=62)
        b = await self.player(level=34)
        config = self.tw.rows['jieyi_config'][1]
        accel = self.tw.rows['jieyi_accelerate_task']
        season = self.tw.rows['jieyi_season_reward'][1]
        mount = self.tw.rows['jieyi_mount_sysd'][1]
        with clock(p8_jieyi) as clock_now:
            jid = await self.create(a)
            solo = await self.player(level=34)
            solo_jid = await self.create(solo)
            rows = await self.call(solo, 'jieyi_fetch_accelerate_task', 1)
            self.assertEqual(self.jie(rows)['errcode'], p8_jieyi.ERR_ACCEL_NOT_ENOUGH_MEMBER)

            members = [a]
            await self.add_member(a, members, b)
            far = await self.player(level=34)
            before = copy.deepcopy(p8_jieyi._state(self.world).teams[jid])
            before_roots = [self.root(player) for player in (a, b)]
            rows = await self.call(a, 'jieyi_fetch_accelerate_task', 1)
            self.assertEqual(self.jie(rows)['errcode'], p8_jieyi.ERR_NOT_IN_TASK_TIME)
            self.assertEqual(p8_jieyi._state(self.world).teams[jid], before)
            self.assertEqual([self.root(player) for player in (a, b)], before_roots)
            # Even during the archived event window, fetching cannot invent
            # completion or treat the jieyi_add multiplier as a score.
            with clock(p8_jieyi, int(datetime(*accel[1]['time'][0]).timestamp())):
                rows = await self.call(a, 'jieyi_fetch_accelerate_task', 1)
            self.assertEqual(self.jie(rows)['errcode'], p8_jieyi.E_JIEYI_TEAM_ERR)
            self.assertEqual(p8_jieyi._state(self.world).teams[jid], before)
            self.assertEqual([self.root(player) for player in (a, b)], before_roots)
            self.assertIn(('gameplay', 'jieyi_fetch_accelerate_task',
                           'task_completion_and_reward_contract_missing'),
                          self.world.app.gaps.records)
            # A historical completion still gates subsequent tasks correctly.
            p8_jieyi._state(self.world).teams[jid]['accelerate_tasks'][1] = 1
            # a different spaceno refuses the accelerate task
            b.actor.body.spaceno = 20002
            rows = await self.call(a, 'jieyi_fetch_accelerate_task', 2)
            self.assertEqual(self.jie(rows)['errcode'], p8_jieyi.ERR_ACCEL_NOT_AROUND)
            b.actor.body.spaceno = 10001

            rows = await self.call(b, 'jieyi_fetch_accelerate_task', 2)
            self.assertEqual(self.jie(rows)['errcode'], p8_jieyi.ERR_ACCEL_NOT_LEADER)
            rows = await self.call(a, 'jieyi_fetch_accelerate_task', 99)
            self.assertEqual(self.jie(rows)['errcode'], 47)
            rows = await self.call(a, 'jieyi_fetch_accelerate_task', 1)
            self.assertEqual(self.jie(rows)['errcode'], p8_jieyi.ERR_TASK_HAS_FETCH)

            rows = await self.call(a, 'jieyi_fetch_accelerate_task', 2)
            self.assertEqual(self.jie(rows)['errcode'], p8_jieyi.ERR_NOT_IN_TASK_TIME)
            self.assertEqual(p8_jieyi._state(self.world).teams[jid]['accelerate_tasks'], {1: 1})
            self.assertEqual(p8_jieyi._state(self.world).teams[jid]['accelerate_reward'], {})
            self.assertEqual(self.root(a)['jieyi_num'], 0)
            self.assertEqual(self.root(a)['histroy_max_jieyi_num'], 0)
            rows = await self.call(a, 'jieyi_fetch_accelerate_task', 4)
            self.assertEqual(self.jie(rows)['errcode'], p8_jieyi.ERR_NOT_FINISH_PRE_TASK)

            rows = await self.call(a, 'jieyi_request_season_reward', 1, 1, 1)
            self.assertEqual(self.jie(rows)['errcode'], p8_jieyi.ERR_NOT_CUR_SEASON_REWARD)
            start = self.tw.get('jieyi_achievement_season', 1)['time'][0]
            clock_now[0] = int(datetime(*start, tzinfo=p8_jieyi.day_play.TZ).timestamp())
            rows = await self.call(a, 'jieyi_request_season_reward', 1, 1, 1)
            self.assertEqual(self.jie(rows)['errcode'], p8_jieyi.ERR_SCORE_LACK)
            rows = await self.call(a, 'jieyi_request_season_reward', 99, 1, 1)
            self.assertEqual(self.jie(rows)['errcode'], p8_jieyi.ERR_NOT_CUR_SEASON_REWARD)
            rows = await self.call(a, 'jieyi_request_season_reward', 1, 1, 99)
            self.assertEqual(self.jie(rows)['errcode'], 54)
            rows = await self.call(a, 'jieyi_request_season_reward', 1, 9, 1)
            self.assertEqual(self.jie(rows)['errcode'], 54)

            state = p8_jieyi._state(self.world)
            state.teams[jid]['jieyi_num'] = season['score']
            state.teams[jid]['histroy_max_jieyi_num'] = mount['qingyi']
            before = copy.deepcopy(state.teams[jid])
            before_roots = [self.root(player) for player in (a, b)]
            for _ in range(2):
                rows = await self.call(a, 'jieyi_request_season_reward', 1, 1, 1)
                ev = self.jie(rows)
                self.assertEqual((ev['event'], ev['errcode']),
                                 (p8_jieyi.EVENT_REQUEST_SCORE_REWARD, p8_jieyi.ERR_SCORE_LACK))
                self.assertEqual(state.teams[jid], before)
                self.assertEqual([self.root(player) for player in (a, b)], before_roots)
            self.assertIn(('gameplay', 'jieyi_request_season_reward',
                           'missing_season_to_score'), self.world.app.gaps.records)
            # A previously persisted claim remains protected from duplicates.
            state.teams[jid]['season_score_reward'][1] = 1
            rows = await self.call(a, 'jieyi_request_season_reward', 1, 1, 1)
            self.assertEqual(self.jie(rows)['errcode'], p8_jieyi.ERR_REWARD_HAS_GOT)

            rows = await self.call(a, 'jieyi_request_season_reward', 1, 2, 11960501)
            self.assertEqual(self.jie(rows)['errcode'], p8_jieyi.ERR_ACHIEVEMENT_NOT_ACHIEVED)
            rows = await self.call(a, 'jieyi_request_season_reward', 1, 2, 1)
            self.assertEqual(self.jie(rows)['errcode'], 54)
            state = p8_jieyi._state(self.world)
            state.teams[jid]['achievement'][11960501] = 1
            before = copy.deepcopy(state.teams[jid])
            before_roots = [self.root(player) for player in (a, b)]
            for _ in range(2):
                rows = await self.call(a, 'jieyi_request_season_reward', 1, 2, 11960501)
                ev = self.jie(rows)
                self.assertEqual((ev['event'], ev['errcode']),
                                 (p8_jieyi.EVENT_REQUEST_ACHIEVEMENT_REWARD,
                                  p8_jieyi.E_JIEYI_TEAM_ERR))
                self.assertEqual(state.teams[jid], before)
                self.assertEqual([self.root(player) for player in (a, b)], before_roots)
            state.teams[jid]['season_achievement_reward'][11960501] = 1
            rows = await self.call(a, 'jieyi_request_season_reward', 1, 2, 11960501)
            self.assertEqual(self.jie(rows)['errcode'], p8_jieyi.ERR_REWARD_HAS_GOT)

            rows = await self.call(solo, 'rpc_get_jieyi_team_mount')
            self.assertEqual(self.jie(rows)['errcode'], p8_jieyi.E_LEVEL_TOO_LOW)
            self.assertEqual(self.jie(rows)['data']['need'], mount['qingyi'])
            rows = await self.call(a, 'rpc_get_jieyi_team_mount')
            ev = self.jie(rows)
            self.assertEqual((ev['event'], ev['errcode']), (p8_jieyi.EVENT_GET_DATA, 0))
            self.assertEqual(ev['data']['mount']['level'], mount['level'])
            self.assertEqual(ev['data']['mount']['mail_no'], mount['mail_no'])
            self.assertEqual(ev['data']['jid'], jid.encode())
            outsider = await self.player(level=34)
            rows = await self.call(outsider, 'rpc_get_jieyi_team_mount')
            self.assertEqual(self.jie(rows)['errcode'], p8_jieyi.E_NOT_IN_JIEYI_TEAM)
            rows = await self.call(outsider, 'jieyi_fetch_accelerate_task', 1)
            self.assertEqual(self.jie(rows)['errcode'], p8_jieyi.ERR_ACCEL_NOT_IN_TEAM)

    async def test_old_recruit_board_create_find_apply_get_self(self):
        a = await self.player(level=62)
        b = await self.player(level=34)
        cfg = self.tw.rows['jieyi_config'][1]
        with clock(p8_jieyi):
            await self.create(a)
            members = [a]
            await self.add_member(a, members, b)
            args = ([], [9, 115], 0, [], [0, 999999], [], [], '招賢納士')
            rows = await self.call(b, 'jieyi_recruit_create', *args)
            self.assertEqual(self.jie(rows)['errcode'], p8_jieyi.E_NOT_LEADER)
            rows = await self.call(a, 'jieyi_recruit_create', [], [9], 0, [], [0, 1], [], [], 'x')
            self.assertEqual(self.jie(rows)['errcode'], p8_jieyi.E_JIEYI_TEAM_ERR)
            rows = await self.call(a, 'jieyi_recruit_create', [], [9, 115], 0, [], [0, 999999], [], [], '')
            self.assertEqual(self.jie(rows)['errcode'], p8_jieyi.E_MSG_SENSITIVE)
            rows = await self.call(a, 'jieyi_recruit_create', *args)
            ev = self.jie(rows)
            self.assertEqual((ev['event'], ev['errcode']), (p8_jieyi.EVENT_JIEYI_RECRUIT_CREATE, 0))
            rid = self.text(ev['data']['recruit_id'])
            self.assertTrue(rid)
            self.assertEqual(self.root(a)['recruit_id'], rid)
            self.assertEqual(self.text(ev['data']['msg']), '招賢納士')
            rows = await self.call(a, 'jieyi_recruit_create', *args)
            self.assertEqual(self.jie(rows)['errcode'], p8_jieyi.ERR_REPUBLISH)

            rows = await self.call(b, 'jieyi_recruit_find', [], [1, 200], [0, 999999], [], [])
            ev = self.jie(rows)
            self.assertEqual((ev['event'], ev['errcode']), (p8_jieyi.EVENT_JIEYI_RECRUIT_FIND, 0))
            self.assertIn(rid, ev['data'])
            self.assertEqual(self.text(ev['data'][rid]['team_name']), '')
            rows = await self.call(b, 'jieyi_recruit_find', [], [100, 115], [0, 999999], [], [])
            self.assertEqual(self.jie(rows)['data'], {})
            rows = await self.call(b, 'jieyi_recruit_find', [1], [1, 200], [0, 999999], [], [])
            self.assertEqual(self.jie(rows)['data'], {})
            rows = await self.call(b, 'jieyi_recruit_find', [], [9], [0, 999999], [], [])
            ev = self.jie(rows)
            self.assertEqual((ev['event'], ev['errcode']), (p8_jieyi.EVENT_JIEYI_RECRUIT_FIND, 1))
            self.assertEqual(ev['data'], {'no_refresh': 1})

            c = await self.player(level=34)
            rows = await self.call(c, 'jieyi_recruit_apply', rid, '帶我一個')
            ev = self.jie(rows)
            self.assertEqual((ev['event'], ev['errcode']), (p8_jieyi.EVENT_JIEYI_RECRUIT_APPLY, 0))
            self.assertEqual(self.text(ev['data']['msg']), '帶我一個')
            rows = await self.call(c, 'jieyi_recruit_apply', rid, '再來')
            self.assertEqual(self.jie(rows)['errcode'], p8_jieyi.ERR_REPUBLISH)
            rows = await self.call(c, 'jieyi_recruit_apply', 'bogus', '')
            self.assertEqual(self.jie(rows)['errcode'], p8_jieyi.E_JIEYI_TEAM_ERR)
            # the team's own leader is already in a jieyi team
            rows = await self.call(a, 'jieyi_recruit_apply', rid, '自己')
            self.assertEqual(self.jie(rows)['errcode'], p8_jieyi.E_ALREADY_IN_JIEYI)
            rows = await self.call(a, 'jieyi_recruit_get_self')
            ev = self.jie(rows)
            self.assertEqual((ev['event'], ev['errcode']), (p8_jieyi.EVENT_JIEYI_RECRUIT_GET_SELF, 0))
            self.assertEqual(len(ev['data']['accept_list']), 1)
            self.assertEqual(ev['data']['accept_list'][0]['pid'], self.wire(c))
            rows = await self.call(c, 'jieyi_recruit_get_self')
            ev = self.jie(rows)
            self.assertEqual(ev['data'], {'recruit_id': b'', 'accept_list': []})

            # recruits expire after jieyi_config.item_time days
            with clock(p8_jieyi, NOW + cfg['item_time'] * 86400 + 1):
                rows = await self.call(c, 'jieyi_recruit_find', [], [1, 200], [0, 999999], [], [])
                self.assertEqual(self.jie(rows)['data'], {})

    async def test_malformed_recruitment_numbers_preserve_textual_tags(self):
        player = await self.player(level=62)
        with clock(p8_jieyi):
            for value in ('²'.encode(), '1' * 5000, str(2**63)):
                for tag, online in ((value, 1), (1, value)):
                    rows = await self.call(player, 'jieyi_recruit_new_publish', 1, tag, '招募', online)
                    self.assertEqual(self.jie(rows)['errcode'], p8_jieyi.E_JIEYI_TEAM_ERR)
            tag = self.world.tw.get('jieyi_people', 1)['single_tag_list'][0]
            rows = await self.call(player, 'jieyi_recruit_new_publish', 1, tag, '招募', b'1')
            self.assertEqual(self.jie(rows)['errcode'], 0)

    async def test_new_recruit_board_nine_routes(self):
        a = await self.player(level=62)
        b = await self.player(level=62)
        c = await self.player(level=34)
        d = await self.player(level=34)
        with clock(p8_jieyi):
            # person board publish (flag 1) needs no team
            rows = await self.call(a, 'jieyi_recruit_new_publish', 9, 1, 'x', 1)
            self.assertEqual(self.jie(rows)['errcode'], 1)
            rows = await self.call(a, 'jieyi_recruit_new_publish', 1, 1, '', 1)
            self.assertEqual(self.jie(rows)['errcode'], p8_jieyi.E_MSG_SENSITIVE)
            rows = await self.call(a, 'jieyi_recruit_new_publish', 1, True, '求隊友', 1)
            self.assertEqual(self.jie(rows)['errcode'], 1)
            rows = await self.call(a, 'jieyi_recruit_new_publish', 1, 1, '求隊友', True)
            self.assertEqual(self.jie(rows)['errcode'], 1)
            rows = await self.call(a, 'jieyi_recruit_new_publish', 1, 1, '求隊友', 1)
            ev = self.jie(rows)
            self.assertEqual((ev['event'], ev['errcode']), (p8_jieyi.EVENT_RECRUIT_PUBLISH, 0))
            person_key = self.text(ev['data']['key'])
            self.assertEqual(person_key, self.wire(a).decode())
            self.assertEqual(ev['data']['publish_flag'], 1)
            self.assertEqual(ev['data']['msg'], '求隊友'.encode())
            rows = await self.call(a, 'jieyi_recruit_new_publish', 1, 1, '重發', 1)
            self.assertEqual(self.jie(rows)['errcode'], p8_jieyi.ERR_REPUBLISH)
            rows = await self.call(a, 'jieyi_recruit_new_publish', 2, 1, '無隊', 1)
            self.assertEqual(self.jie(rows)['errcode'], p8_jieyi.E_NOT_IN_JIEYI_TEAM)

            jid = await self.create(b)
            members = [b]
            await self.add_member(b, members, c)
            rows = await self.call(c, 'jieyi_recruit_new_publish', 2, 1, '隊員發', 1)
            self.assertEqual(self.jie(rows)['errcode'], p8_jieyi.E_NOT_LEADER)
            rows = await self.call(b, 'jieyi_recruit_new_publish', 2, 1, '結義招人', 1)
            ev = self.jie(rows)
            self.assertEqual((ev['event'], ev['errcode']), (p8_jieyi.EVENT_RECRUIT_PUBLISH, 0))
            self.assertEqual(self.text(ev['data']['key']), jid)
            self.assertEqual(self.root(b)['online_tags'], [1])
            self.assertEqual(self.root(b)['refresh_time'], NOW)
            self.assertEqual(self.root(c)['online_tags'], [1])
            rows = await self.call(b, 'jieyi_recruit_new_publish', 2, 1, '重複', 1)
            self.assertEqual(self.jie(rows)['errcode'], p8_jieyi.ERR_REPUBLISH)

            # list boards (pull_flag 1 person, 2/3 teams)
            rows = await self.call(d, 'jieyi_recruit_new_get_info', 1, 0, 0, 0, 0, '', 0, 0)
            ev = self.jie(rows)
            self.assertEqual((ev['event'], ev['errcode']), (p8_jieyi.EVENT_GET_RECRUIT_LIST, 0))
            self.assertEqual(ev['data']['pull_flag'], 1)
            # only the flag-1 person post is on the person board; b posted a team
            self.assertEqual(ev['data']['total'], 1)
            self.assertEqual({p['key'] for p in ev['data']['list']}, {person_key.encode()})
            rows = await self.call(d, 'jieyi_recruit_new_get_info', 2, 0, 0, 0, 0, '', 0, 0)
            ev = self.jie(rows)
            self.assertEqual(ev['data']['pull_flag'], 2)
            self.assertEqual(ev['data']['total'], 1)
            self.assertEqual(ev['data']['list'][0]['key'], jid.encode())
            self.assertEqual(ev['data']['list'][0]['team_num'], 2)
            rows = await self.call(d, 'jieyi_recruit_new_get_info', 3, 0, 0, 0, 0, '', 0, 0)
            ev = self.jie(rows)
            self.assertEqual(ev['data']['pull_flag'], 3)
            self.assertEqual(ev['data']['total'], 1)
            rows = await self.call(d, 'jieyi_recruit_new_get_info', 1, 0, 0, 0, 0, '俠客1001', 0, 0)
            self.assertEqual(self.jie(rows)['data']['total'], 1)
            rows = await self.call(d, 'jieyi_recruit_new_get_info', 1, 99, 0, 0, 0, '', 0, 0)
            ev = self.jie(rows)
            self.assertEqual(ev['data']['page_id'], 0)
            rows = await self.call(d, 'jieyi_recruit_new_get_info', 7, 0, 0, 0, 0, '', 0, 0)
            self.assertEqual(self.jie(rows)['errcode'], 1)

            rows = await self.call(a, 'jieyi_recruit_new_get_self_person_info')
            ev = self.jie(rows)
            self.assertEqual((ev['event'], ev['errcode']), (p8_jieyi.EVENT_SELF_INFO_PERSON, 0))
            self.assertEqual(ev['data']['publish']['key'], person_key.encode())
            self.assertEqual(ev['data']['invite_info'], [])
            rows = await self.call(b, 'jieyi_recruit_new_get_self_team_info')
            ev = self.jie(rows)
            self.assertEqual((ev['event'], ev['errcode']), (p8_jieyi.EVENT_SELF_INFO_TEAM, 0))
            self.assertEqual(ev['data']['publish']['key'], jid.encode())
            self.assertEqual(ev['data']['require_info'], [])
            self.assertEqual(ev['data']['invite_info'], [])

            # team invites the person poster (a)
            rows = await self.call(c, 'jieyi_recruit_new_invite_person', person_key, '來吧')
            self.assertEqual(self.jie(rows)['errcode'], p8_jieyi.E_NOT_LEADER)
            rows = await self.call(b, 'jieyi_recruit_new_invite_person', 'bogus', '來吧')
            self.assertEqual(self.jie(rows)['errcode'], p8_jieyi.E_INVITE_HAS_NO_NEW)
            rows = await self.call(b, 'jieyi_recruit_new_invite_person', self.wire(c), '隊友')
            self.assertEqual(self.jie(rows)['errcode'], p8_jieyi.E_ALREADY_IN_JIEYI)
            rows = await self.call(b, 'jieyi_recruit_new_invite_person', person_key, '來吧')
            ev = self.jie(rows)
            self.assertEqual((ev['event'], ev['errcode']), (p8_jieyi.EVENT_INVITE_PERSON, 0))
            self.assertEqual(ev['data']['pid'], self.wire(a))
            self.assertEqual(len(ev['data']['invite_info']), 1)
            rows = await self.call(b, 'jieyi_recruit_new_invite_person', person_key, '再來')
            self.assertEqual(self.jie(rows)['errcode'], p8_jieyi.ERR_REPUBLISH)
            rows = await self.call(a, 'jieyi_recruit_new_get_self_person_info')
            ev = self.jie(rows)
            self.assertEqual(len(ev['data']['invite_info']), 1)
            self.assertEqual(ev['data']['invite_info'][0]['jid'], jid.encode())
            rows = await self.call(b, 'jieyi_recruit_new_get_self_team_info')
            self.assertEqual(len(self.jie(rows)['data']['invite_info']), 1)

            # d applies to join the team
            rows = await self.call(b, 'jieyi_recruit_new_request_team', jid, '同去')
            self.assertEqual(self.jie(rows)['errcode'], p8_jieyi.E_ALREADY_IN_JIEYI)
            rows = await self.call(d, 'jieyi_recruit_new_request_team', 'bogus', '')
            self.assertNotEqual(self.jie(rows)['errcode'], 0)
            rows = await self.call(d, 'jieyi_recruit_new_request_team', jid, '同去')
            ev = self.jie(rows)
            self.assertEqual((ev['event'], ev['errcode']), (p8_jieyi.EVENT_REQUEST_TEAM, 0))
            self.assertEqual(ev['data']['jid'], jid.encode())
            rows = await self.call(d, 'jieyi_recruit_new_request_team', jid, '再報')
            self.assertEqual(self.jie(rows)['errcode'], p8_jieyi.ERR_REPUBLISH)
            rows = await self.call(b, 'jieyi_recruit_new_get_self_team_info')
            require = self.jie(rows)['data']['require_info']
            self.assertEqual(len(require), 1)
            self.assertEqual(require[0]['pid'], self.wire(d))

            rows = await self.call(c, 'jieyi_recruit_new_delete_team', self.wire(d))
            self.assertEqual(self.jie(rows)['errcode'], p8_jieyi.E_NOT_LEADER)
            rows = await self.call(b, 'jieyi_recruit_new_delete_team', self.wire(a))
            ev = self.jie(rows)
            self.assertEqual((ev['event'], ev['errcode']), (p8_jieyi.EVENT_INVITE_TEAM_DELETE, 1))
            self.assertEqual(len(ev['data']['require_info']), 1)
            rows = await self.call(b, 'jieyi_recruit_new_delete_team', self.wire(d))
            ev = self.jie(rows)
            self.assertEqual((ev['event'], ev['errcode']), (p8_jieyi.EVENT_INVITE_TEAM_DELETE, 0))
            self.assertEqual(ev['data']['require_info'], [])

            # a deletes the received invite (by team leader pid)
            rows = await self.call(a, 'jieyi_recruit_new_delete_person', self.wire(b))
            ev = self.jie(rows)
            self.assertEqual((ev['event'], ev['errcode']), (p8_jieyi.EVENT_INVITE_PERSON_DELETE, 0))
            self.assertEqual(ev['data']['invite_info'], [])
            rows = await self.call(b, 'jieyi_recruit_new_get_self_team_info')
            self.assertEqual(self.jie(rows)['data']['invite_info'], [])
            rows = await self.call(a, 'jieyi_recruit_new_delete_person', self.wire(b))
            self.assertEqual(self.jie(rows)['errcode'], p8_jieyi.E_JIEYI_TEAM_ERR)

            # delete own posts
            rows = await self.call(a, 'jieyi_recruit_new_delete')
            ev = self.jie(rows)
            self.assertEqual((ev['event'], ev['errcode']), (p8_jieyi.EVENT_DELETE_PUBLISH, 0))
            self.assertEqual(ev['data']['publish_flag'], 1)
            rows = await self.call(b, 'jieyi_recruit_new_delete')
            ev = self.jie(rows)
            self.assertEqual(ev['data']['publish_flag'], 2)
            rows = await self.call(b, 'jieyi_recruit_new_delete')
            self.assertEqual(self.jie(rows)['errcode'], p8_jieyi.E_JIEYI_TEAM_ERR)
            rows = await self.call(d, 'jieyi_recruit_new_get_info', 1, 0, 0, 0, 0, '', 0, 0)
            self.assertEqual(self.jie(rows)['data']['total'], 0)
            rows = await self.call(d, 'jieyi_recruit_new_get_info', 2, 0, 0, 0, 0, '', 0, 0)
            self.assertEqual(self.jie(rows)['data']['total'], 0)


if __name__ == '__main__':
    unittest.main()
