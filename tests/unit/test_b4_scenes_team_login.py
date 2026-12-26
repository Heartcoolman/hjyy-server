"""Structural checks use all 138 real B4 scene tables, including navigation data."""
from collections import Counter, deque
from types import SimpleNamespace as NS
import unittest
from unittest.mock import patch

from hjyy.diagnostics.rpc_catalog import RpcCatalog
from hjyy.entities.avatar_members.imp_b4_scenes_team_login import ROUTES
from hjyy.services import b4_scenes_team_login as svc
from hjyy.services.scene_catalog import SceneCatalog
from hjyy.services.tables import TableError, position
from hjyy.services.tw_data import TwData
from hjyy.services.tw_export import EXPORT, supplement_lock
from hjyy.sync import b4_scenes_team_login as fields, live
from hjyy.sync.schema import View
from hjyy.sync.tw_permissions import verify_permissions


class B4(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tw = TwData.load()
        cls.catalog = SceneCatalog(cls.tw)

    def test_all_scene_layers(self):
        layers = Counter()
        for group, names in supplement_lock().items():
            if not group.startswith('tw-typed-b4-'):
                continue
            for name in names:
                if not name.startswith('spaces.'):
                    continue
                _, key, kind = name.split('.')
                scene = int(key[1:])
                rows = self.tw.rows[name]
                layers[kind] += 1
                if kind == 'navipoint':
                    self.assertNotIn(kind, self.catalog.layers(scene))
                    for serial, row in rows.items():
                        self.assertEqual(serial, row['serial_id'])
                        self.assertTrue(position(row['position']))
                elif kind == 'npc':
                    self.assertEqual(self.catalog.scene(scene)['points'], len(rows))
                else:
                    self.assertEqual(self.catalog.layers(scene)[kind], len(rows))
                    for serial, row in rows.items():
                        self.assertEqual(self.catalog.layer_point(scene, kind, serial), row)
        self.assertEqual(layers, dict(navipoint=36, region=33, transportation_npc=27,
                                      interactPointStuff=23, trap=18, npc=1))

    def test_boundary_and_inactive_points(self):
        cat = self.catalog
        for scene, kind in ((810, 'region'), (815, 'transportation_npc'), (810, 'trap'),
                            (810, 'interactPointStuff')):
            rows = self.tw.rows[f'spaces.s{scene}.{kind}']
            key, row = next((k, r) for k, r in rows.items() if
                            kind == 'region' or r.get('is_loaded') and not r.get('no_need_create'))
            xyz = row['region_coordinate'][0] if kind == 'region' else row['position']
            self.assertIn(key, cat.at_position(scene, kind, xyz))
            self.assertNotIn(key, cat.at_position(scene, kind, self.tw.get('scene_info', 74)['entrance']))
        with self.assertRaises(TableError):
            cat.layer_point(True, 'region', 1)
        with self.assertRaises(TableError):
            cat.at_position(810, 'trap', (0, float('nan'), 0))
        with self.assertRaises(TableError):
            cat.layer_point(810, 'transportation_npc', 1)

    def test_routes_and_visibility(self):
        catalog = RpcCatalog.load(EXPORT)
        self.assertEqual(len(ROUTES), 13)
        for name, method in ROUTES.items():
            self.assertEqual(method.signatures, set(catalog.get(name).sampled_arities))
        schema = fields.extend(live.CATALOG)
        self.assertFalse(schema.child('team_tag').allows(View.OBSERVER))
        self.assertFalse(schema.child('conduct').allows(View.OBSERVER))
        self.assertFalse(schema.child('match').child('match_waiting_scene').allows(View.OBSERVER))
        with patch.dict('hjyy.sync.tw_permissions._GROUPS', fields.PERMISSIONS_GROUPS):
            verify_permissions(schema)

    def test_team_tag_and_waiting(self):
        data = {}
        fields.restore(data)
        task = next(iter(self.tw.rows['team_task']))
        for _ in range(2):
            svc.set_like(data, task, True)
        self.assertEqual(data['team_tag']['like_list'], [task])
        fields.restore(data)
        self.assertEqual(data['team_tag']['like_list'], [task])
        svc.set_like(data, task, False)
        self.assertEqual(data['team_tag']['like_list'], [])
        scene, config = next(iter(self.tw.rows['waiting_match_param'].items()))
        other = config['gameplay_id']
        key = next(k for k, row in self.tw.rows['match_param'].items()
                   if row.get('gameplay_id') == config['gameplay_id'])
        self.assertNotEqual(key, other)
        data['match'].update(match_waiting_scene={scene: config['wait_match_state_id']},
                             match_dict={key: 1, other: 1})
        svc.quit_waiting(data, self.tw)
        self.assertEqual(data['match'], dict(match_waiting_scene={}, match_dict={other: 1}))

    def test_arrival_profiles_share_one_write_without_skipping_notices(self):
        from hjyy.protocol.entity_id import new_id
        from hjyy.services.teams import Connection, Event, Group, event
        members = [new_id() for _ in range(10)]
        squad = Group(new_id(), members[0], members, {})
        link = Connection(None)
        moves = tuple(event(Event.MEMBER, pid=pid) for pid in members)
        for pid, notice in zip(members, moves):
            squad.profiles[pid] = dict(pid=pid, space_no=2084)
            link.enqueue(squad.snapshot(pid), (notice,))
        self.assertEqual(len(link.queue), 1)
        snapshot, notices = link.queue[0]
        self.assertEqual(snapshot['players_base'], squad.profiles)
        self.assertEqual(notices, moves)
        link.enqueue(squad.snapshot(members[0]), (moves[0],))
        link.enqueue(squad.snapshot(members[0]), (event(Event.SWAP),))
        link.enqueue(squad.snapshot(members[0]), (moves[1],))
        self.assertEqual(len(link.queue), 4)

    def test_conduct_authority_and_scope(self):
        from hjyy.protocol.entity_id import new_id
        a, b, guest = new_id(), new_id(), new_id()
        team = NS(tid=new_id(), leader=a, profiles={a: {}, b: {}}, commands=svc.Commands())
        book = NS(by_member={a: team, b: team}, active=lambda uid: uid,
                  connections={uid: NS(commands=deque()) for uid in (a, b, guest)})
        world = NS(tw=self.tw, teams=book)
        player = NS(session=NS(entity=NS(wire_id=b)), view=NS(private_monsters={}))
        reply = svc.conduct(world, player, 'conduct_team', [b'gather'])
        self.assertEqual(reply['errcode'], svc.NOT_LEADER)
        player.session.entity.wire_id = a
        reply = svc.conduct(world, player, 'conduct_team', [b'gather'])
        self.assertEqual(reply['data']['cmd'], 'gather')
        self.assertEqual(svc.conduct(world, player, 'conduct_team', [b'gather'])['errcode'],
                         svc.COOLDOWN)
        player.actor = NS(guid=a)
        with patch('hjyy.services.combat.visible', return_value=NS(guid=b)):
            self.assertEqual(svc.conduct(world, player, 'conduct_target', [b'follow', guest])['errcode'],
                             svc.FACTION)
            self.assertEqual(svc.conduct(world, player, 'conduct_target', [b'follow', b])['errcode'],
                             svc.OK)
        self.assertEqual(team.commands.marks, {b: 'follow'})
        self.assertEqual(svc.conduct(world, player, 'conduct_clean_all_targets', [])['data'],
                         dict(target_ids=[b]))
        self.assertEqual(len(book.connections[b].commands), 3)
        self.assertFalse(book.connections[guest].commands)
