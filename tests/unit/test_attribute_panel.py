"""63.1.1.79 character sheet requests, including the owner's login prefetch."""
import unittest

from hjyy.services import equipment, growth
from hjyy.services.attribute_panel import AttributePanel, ATTR_REQUEST, CORE_REQUEST
from hjyy.services.tw_data import TwData
from hjyy.sync.engine import Properties
from hjyy.sync.live import CATALOG, LIVE_VERSION
from hjyy.sync.schema import View


class PanelTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tw = TwData.load()

    def setUp(self):
        state = dict(base=dict(level=20, school=3, exp=self.tw.level_start(20)),
                     attr=dict(HP=100, HP_MAX=100))
        equipment.initialize(state, self.tw)
        growth.initialize(state, self.tw)
        self.props = Properties(1, CATALOG, LIVE_VERSION, state)
        self.panel = AttributePanel()

    def query(self, keys):
        method, values = self.panel.query(self.props, self.tw, ATTR_REQUEST,
                                         [key.encode() for key in keys])
        self.assertEqual(method, 'rpc_get_attr_back')
        return values

    def test_login_basic_advanced_and_bonus_requests(self):
        # PRE_ATTR_KEY, then the basic and advanced tabs of character_property_info.
        login = ('XIUWEI P_ATK_MIN P_ATK_MAX M_ATK_MIN M_ATK_MAX PRO_ATK_F P_DEF M_DEF '
                 'HIT HIT_RE CRI CRI_RE RATE_UP_CRI PRO_PEN_F').split()
        login.extend(f'PRO_{kind}_{letter}' for letter in 'ABCDE' for kind in ('ATK', 'PEN', 'DEF'))
        owner = self.props.snapshot_root('attr', View.OWNER)
        self.assertEqual(self.query(login), {key: owner[key] for key in login})
        basic = login[1:14] + 'HP_MAX MP_MAX RATE_RE_CRI PVP_DMG_UP PVP_DMG_RE DMG_DC DMG_WX'.split()
        detail = [prefix + key for key in basic for prefix in ('STEADY_', 'VARI_')]
        values = self.query(detail + ['BUFF_SP_HP_MAX', 'DMG_DC_FIRST', 'IS_TP_HUANJING'])
        self.assertEqual(values.keys(), {*detail, 'HP_MAX', 'DMG_DC_FIRST', 'IS_TP_HUANJING'})
        self.assertEqual((values['HP_MAX'], values['STEADY_HP_MAX'], values['VARI_HP_MAX']),
                         (2115, 2114, 0))
        self.assertEqual((values['STEADY_M_ATK_MAX'], values['VARI_M_ATK_MAX'], values['VARI_DMG_WX']),
                         (73, 0, 0))
        elements = login[14:] + ['PRO_PEN_UP_' + k for k in 'ABCDE']
        high = [prefix + key for key in elements for prefix in ('STEADY_', 'VARI_')]
        schools = [f'SCHOOL_{n}_DMG_{kind}' for n in range(1, 11) for kind in ('UP', 'RE')]
        values = self.query(high + schools + ['BUFF_' + k for k in schools])
        self.assertEqual(values.keys(), {*high, *schools})
        self.assertEqual((values['STEADY_PRO_DEF_E'], values['SCHOOL_10_DMG_RE']), (20, 0))
        bonus = 'CON STR VQI END GUA CRI_RATE_UP'.split()
        self.assertEqual(self.query(bonus), {key: owner[key] for key in bonus})
        self.assertEqual(self.query(['IS_DMG_DC']), {})
        self.assertEqual(self.query(['XIUWEI', 'base']), {'XIUWEI': 2858})
        self.assertEqual(self.props.revision, 0)

    def test_character_core_table_duplicates_and_invalid_queries(self):
        rows = self.tw.rows['character_core_attr'].values()
        names = [r['prop_name_value'] for r in rows if r.get('prop_name_value')]
        method, values = self.panel.query(self.props, self.tw, CORE_REQUEST,
                                          [key.encode() for key in names])
        self.assertEqual(method, 'rpc_character_event')
        self.assertEqual(len(set(names)), 12)
        self.assertEqual(values, dict(event=17, error_code=0, data=dict.fromkeys(names, 0)))
        for request in ([], [b'\xff'], [b'CHARACTER_HP_MAX'] * (len(rows) + 1),
                        [b'CHARACTER_HP_MAX', b'XIUWEI'], [b'base'], [b'AA.HP']):
            self.assertIsNone(self.panel.query(self.props, self.tw, CORE_REQUEST, request))
        self.assertEqual(self.panel.core, values['data'])
        self.assertEqual(self.panel.attrs, {})

    def test_observer_and_ordinary_vital_changes_never_refresh_the_panel(self):
        props = self.props
        owner, peer = props.join('owner', 1, 1), props.join('peer', 1, 2)
        for who in (owner, peer):
            props.sent(props.prepare(who))
        self.query(['XIUWEI'])
        with props.edit() as state:
            state['attr']['HP'] -= 1
        for who in (owner, peer):
            delivery = props.prepare(who)
            self.assertEqual(list(self.panel.updates(props, self.tw, delivery)), [])
            props.sent(delivery)
        with props.edit() as state:
            base = state['base']
            self.tw.grant_exp(base, self.tw.level_start(21) - base['exp'])
            growth.recalculate(state, self.tw)
        self.assertEqual(list(self.panel.updates(props, self.tw, props.prepare(peer))), [])
        new = props.snapshot_root('attr', View.OWNER)['XIUWEI']
        self.assertGreater(new, 2858)
        delta = props.prepare(owner)
        self.assertEqual(list(self.panel.updates(props, self.tw, delta)), [
            ('rpc_get_attr_back', dict(XIUWEI=new)),
            ('rpc_xiuwei_increase', dict(old_xiuwei=2858, new_xiuwei=new)),
        ])
        self.assertEqual(list(self.panel.updates(props, self.tw, delta)), [])
