"""Recovery schedules on real TW consumables, with deterministic server time."""
from copy import deepcopy
import unittest

from hjyy.services import recovery, stacks
from hjyy.services.task_items import NORMAL_BAG, NormalItems, item_entries
from hjyy.services.tw_contracts import property_schema
from hjyy.services.tw_data import TwData
from hjyy.sync.live import CATALOG, FieldError
from hjyy.sync.recovery import COOLDOWNS, DATA, TIMERS
from hjyy.sync.schema import View


class Recovery(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tw = TwData.load()
        cls.items = NormalItems.load(cls.tw)

    def state(self, no, *, level=1):
        data = dict(base=dict(level=level), attr=dict(HP=1, HP_MAX=100000, MP=1, MP_MAX=50000))
        self.items.initialize(data)
        self.items.grant(data, no, 2)
        (key, _), = item_entries(data[NORMAL_BAG])
        recovery.advance(data, self.tw, 1000, login=True)
        return data, key

    def consume(self, state, key, count=1, *, in_battle=False):
        return recovery.consume(state, self.tw, key, count, 1000, in_battle=in_battle)

    def test_client_only_cooldown_and_private_schedule(self):
        doc = property_schema()
        self.assertEqual(doc['root_entities']['avatar']['properties'][DATA]['flag_mask'], 2)
        self.assertNotIn(DATA, doc['root_entities']['other_avatar']['properties'])
        drug = doc['modules']['hexm/common/property_define/avatar/drug.py']['classes'][0]
        fields = {prop['name']: prop['flag_mask'] for prop in drug['properties']}
        state, key = self.state(315000)
        self.assertEqual(self.consume(state, key), 0)
        for name in COOLDOWNS.values():
            self.assertEqual(fields[name], 2)
        self.assertNotIn(DATA, CATALOG.project(state, View.STORE))
        self.assertNotIn(TIMERS, CATALOG.project(state, View.OWNER))
        self.assertNotIn(DATA, CATALOG.project(state, View.OBSERVER))
        self.assertNotIn(TIMERS, CATALOG.project(state, View.OBSERVER))

    def test_food_and_medicine_templates_with_separate_cd_and_amounts(self):
        cases = {313001: ('HP', 0, 134, 10), 314001: ('MP', 0, 400, 10),
                 315000: ('HP', 759, 56, 50), 316001: ('MP', 2600, 176, 60),
                 315012: ('HP', 40000, 3000, 50)}
        for no, (resource, instant, per_second, cooldown) in cases.items():
            with self.subTest(no=no):
                state, key = self.state(no, level=160)
                kind = self.tw.get('stuff_items', no)['subtype']
                self.assertEqual(self.consume(state, key), 0)
                self.assertEqual(state['attr'][resource], 1 + instant)
                self.assertEqual(state[DATA][COOLDOWNS[kind]], cooldown)
                self.assertEqual(state[NORMAL_BAG][key]['wrap_count'], 1)
                saved = deepcopy(state)
                self.assertEqual(self.consume(state, key), recovery.COOLING[resource])
                self.assertEqual(state, saved)
                recovery.advance(state, self.tw, 1999)
                self.assertEqual(state, saved)
                recovery.advance(state, self.tw, 4000)
                self.assertEqual(state['attr'][resource], 1 + instant + 3 * per_second)
                restored = CATALOG.project(state, View.STORE)
                for _ in range(2):
                    recovery.advance(restored, self.tw, 5000, login=True)
                    self.assertEqual(restored['attr'][resource], 1 + instant + 4 * per_second)
                    self.assertEqual(restored[DATA][COOLDOWNS[kind]], cooldown - 4)
                recovery.advance(restored, self.tw, 1000 + cooldown * 1000)
                self.assertEqual(restored['attr'][resource], 1 + instant + 10 * per_second)
                self.assertEqual(restored[DATA][COOLDOWNS[kind]], 0)
                self.assertEqual(restored[TIMERS], {})

    def test_dead_character_and_interrupted_course_cannot_heal_after_revival(self):
        data, key = self.state(313001)
        self.assertEqual(self.consume(data, key), 0)
        data['attr']['HP'] = 0
        recovery.cancel_on_death(data, self.tw)
        self.assertEqual(self.consume(data, key), recovery.FORBIDDEN)
        recovery.advance(data, self.tw, 2000, login=True)
        self.assertEqual(data['attr']['HP'], 0)
        data['attr']['HP'] = 100
        self.assertTrue(recovery._due(data[TIMERS], self.tw, 11000))
        recovery.advance(data, self.tw, 11000)
        self.assertEqual(data['attr']['HP'], 100)
        self.assertEqual(data[TIMERS], {})

    def test_unknown_or_unusable_items_never_consume(self):
        for no, rejected in ((313002, recovery.LOW_LEVEL), (369001, stacks.BAD_ITEM)):
            state, key = self.state(no)
            saved = deepcopy(state)
            self.assertEqual(self.consume(state, key), rejected)
            self.assertEqual(state, saved)
        state, key = self.state(313001)
        saved = deepcopy(state)
        self.assertEqual(self.consume(state, key, in_battle=True), recovery.IN_BATTLE)
        self.assertEqual(self.consume(state, None), stacks.BAD_ID)
        for count in (True, -1, 0, 2, 3, 1.0, []):
            self.assertEqual(self.consume(state, key, count), stacks.BAD_COUNT)
        self.assertEqual(state, saved)
        state['attr']['HP'] = state['attr']['HP_MAX']
        self.assertEqual(self.consume(state, key), recovery.FULL['HP'])
        self.assertEqual(state[NORMAL_BAG], saved[NORMAL_BAG])
        state[TIMERS][13] = dict(No=313001, ticks=11, start_ms=10)
        with self.assertRaises(FieldError):
            recovery.advance(state, self.tw, 1000, login=True)
