"""TW 63.1.1.79 festival dependencies. Static data only, server-only draft.

festival_activity_manager:226,235,978, festival_activity_util:68–107,
festival_service:1123,1448–1453 read entrance.activity_id, switch, time
windows, duiying_renwu and sign_no. A script string is never executable here.
Only the literal shop-id argument from reviewed goto_btn_config forms is
recognized for archival shops no longer indexed by festival_shop.
"""
from collections import Counter, defaultdict
from dataclasses import dataclass
from types import MappingProxyType

from .tables import TableError, positive

FULL, GENERIC, PLUGIN, MISSING, DISABLED = (
    'full', 'generic', 'plugin_required', 'missing_reference', 'disabled')
MISSING_MODES = frozenset((155, 159, 160, 163, 571, 708, 913, 915, 942))
# SERVER_DRAFT_POLICY: exclusions from the Lv129 release. Identify them only by
# archived event/GUI names (e.g. 48, 73, 284, 671), never by invented RPCs.
_DISABLED = ('宅邸', '装修', '家园', '乐坊', '天慕雅苑', '侠缘', '萌宠', '宠物',
             '躲猫猫', '麻将', '狼人杀', '斗鸡', 'homeworld', 'homeland',
             'realpet', 'xy_party', 'xiayuan', 'pageant', 'mahjong', 'werewolf')
_SHOP_CALLS = ('G.service.festival_shop.open_festival_sale_ui($param$,shop_id=',
               'G.service.festival_shop.open_full_screen_activity_shop(shop_id=',
               'G.service.festival_shop.open_festival_sale_ui(shop_id=')


class InvalidPlan(ValueError):
    """An operator-facing explanation, with no account or player data."""


@dataclass(frozen=True, slots=True)
class Plugin:
    """Trusted local adapters only. State is per running slot, never a client input.

    start(window) creates transient state. cleanup(state) must be idempotent.
    apply(state, transaction, rpc, args) mutates only the detached transaction.
    """
    activity_id: int
    rpcs: tuple
    tables: tuple
    start: object
    apply: object
    cleanup: object


@dataclass(frozen=True, slots=True)
class Capability:
    status: str
    components: tuple = ()
    reason: str = ''

    @property
    def supported(self):
        return self.status in (FULL, GENERIC)

    def as_dict(self):
        return dict(status=self.status, components=list(self.components), reason=self.reason)


def _literal_shop(action):
    for prefix in _SHOP_CALLS:
        if action.startswith(prefix) and action.endswith(')'):
            token = action[len(prefix):-1]
            if token.isascii() and token.isdecimal():
                return int(token)


def _same_dates(a, b):
    return (a.get('start_time') and a.get('start_time') == b.get('start_time')
            and a.get('end_time') == b.get('end_time'))


def _expect(ok, table, key=None):
    if not ok:
        raise TableError(table, key, reason='festival_reference')


class Catalog:
    def __init__(self, tw, plugins=(), *, rpc_names=()):
        self.tw = tw
        rows = tw.rows
        self.entrances = rows['festival_activity_entrance_config']
        self.modes = rows['festival_activity_table']
        self.shops = rows['festival_shop']
        self.sales = rows['festival_sale']
        self.sale_index = rows['festival_sale_data_index']
        self.loop = rows['loop_task']
        self._verify()
        self.plugins = {}
        self.plugin_rpcs = {}
        for plugin in plugins:
            n = plugin.activity_id
            if (not positive(n) or n not in self.modes or n in self.plugins
                    or not plugin.rpcs or len(set(plugin.rpcs)) != len(plugin.rpcs)
                    or not set(plugin.rpcs) <= set(rpc_names)
                    or any(name in self.plugin_rpcs for name in plugin.rpcs)
                    or not all(rows.get(key) for key in plugin.tables)
                    or not all(callable(f) for f in (plugin.start, plugin.apply, plugin.cleanup))):
                raise InvalidPlan('插件缺少已核验的活动、请求、表或生命周期函数')
            self.plugins[n] = plugin
            self.plugin_rpcs.update(dict.fromkeys(plugin.rpcs, n))

        self.shop_modes = defaultdict(set)
        self.exchanges = defaultdict(set)
        self.rebates = defaultdict(set)
        self.lottery = defaultdict(list)
        self.tokens = defaultdict(set)
        self.commits = {}
        self.compose = {}
        self.circles = {}
        self.boxes = {}
        self.box_shops = {}
        self.bundles = {}
        self.line_boxes = set()
        self.loops = defaultdict(set)
        self._index()
        self.mode_info = {n: self._capability(n, d) for n, d in self.modes.items()}
        self.entrance_info = {n: self._entrance(v['activity_id']) for n, v in self.entrances.items()}

    def _verify(self):
        rows = self.tw.rows
        refs = {m for row in self.entrances.values() for m in row['activity_id']}
        self.missing = frozenset(refs - self.modes.keys())
        _expect(len(self.entrances) == 114 and len(self.modes) == 1195
                and len(refs) == 833 and self.missing == MISSING_MODES,
                'festival_activity_entrance_config')
        for k, v in self.entrances.items():
            _expect(v['id'] == k and v['activity_id'] and
                    (v.get('time_server') or (v.get('start_time') and v.get('end_time'))),
                    'festival_activity_entrance_config', k)
        for k, v in self.modes.items():
            _expect(v['id'] == k, 'festival_activity_table', k)
        # FestivalSaleService.get_festival_sale_item_infos:56–85,105.
        for k, v in self.shops.items():
            a = v['activity_no']
            idx = v['data_index']
            _expect(rows['festival_shop_data_activity2index'][a]['data_index'] == idx
                    and rows['festival_shop_data_idx2activity'][idx]['activity_no'] == a,
                    'festival_shop', k)
        for i, v in rows['festival_shop_ui_to_activity'].items():
            _expect(v['jump_args'] == i and
                    rows['festival_shop_data_idx2activity'][v['data_index']]['activity_no']
                    == v['activity_no'], 'festival_shop_ui_to_activity')
        indexed = set()
        for idx, v in self.sale_index.items():
            for item in v['stuffs']:
                _expect(self.sales[item]['data_index'] == idx and item not in indexed,
                        'festival_sale_data_index', item)
                indexed.add(item)
        _expect(indexed == self.sales.keys(), 'festival_sale')
        for idx, v in rows['festival_rebate_data_index'].items():
            _expect(idx in rows['festival_rebate_intro'] and all(
                rows['festival_rebate'][i]['data_index'] == idx for i in v['rebates']),
                'festival_rebate_data_index', idx)
        for idx, v in rows['festival_box_drop_preview_index'].items():
            _expect(all(rows['festival_box_drop_preview'][i]['data_index'] == idx
                        for i in v['id_list']), 'festival_box_drop_preview_index', idx)
        for v in rows['festival_activity_give'].values():
            _expect(v == rows['festival_activity_give_fkey'][v['festival_id']],
                    'festival_activity_give', v['id'])
        # Read the full auxiliary dictionaries for GM inspection. They contain
        # UI/decomposition hints, not unconditional grants or activation rules.
        self.auxiliary = MappingProxyType({name: rows[name] for name in (
            'festival_activity_extra_entrance', 'festival_no_2_twid', 'festival_shop_open',
            'festival_tab_list', 'festival_rebate_token_declare', 'festival_precious_token_list',
            'festival_high_token_rebate', 'festival_box_drop_preview_index')})
        # festival_box_sale_tab:485–498 compares the real inventory against
        # tongbao_id. Never accept an arbitrary preview item as a currency.
        self.precious = {no: tuple(v['fenjie_reward'])
                         for v in rows['festival_precious_token_list'].values()
                         for no in v['tongbao_id']
                         if rows['stuff_items'].get(no, {}).get('decompose') == v['fenjie_reward']}
        self.spawns = self._refresh_points()

    def _refresh_points(self):
        # guren_zhisi_service:34 checks npc_batch[1].npc_id. There is no
        # festival foreign key in this archive. Only a GM-selected refresh_id
        # can attach this component. SERVER_DRAFT_POLICY: one occurrence per
        # template, rotating through the indexed areas in their archived order.
        r = self.tw.rows
        areas, result = [], {}
        for key, area in r['activity_npc_refresh_area'].items():
            meta = r['activity_npc_refresh_area_data'][key]
            _expect(meta['id'] == area['area_id'] == key and bool(meta['area_name']),
                    'activity_npc_refresh_area_data', key)
            group = []
            for index, pid in enumerate(area['id']):
                point = r['activity_npc_refresh_pos'][pid]
                _expect(point['area_id'] == key and area['space_no'] == point['space_no']
                        and tuple(area['position'][index]) == tuple(point['position'])
                        and area['orientation'][index] == point['orientation']
                        and point['space_no'] in r['scene_info'], 'activity_npc_refresh_pos', pid)
                group.append(point)
            areas.append(group)
        points = [group[i] for i in range(max(map(len, areas))) for group in areas if i < len(group)]
        for key, batch in r['activity_npc_refresh_npc_batch'].items():
            actors = []
            for idx, template in enumerate(batch['npc_id']):
                npc = r['activity_npc_refresh_npc'][template]
                _expect(npc['refresh_id'] == key and batch['id'][idx] == npc['id']
                        and r['npcs'][template]['npc_id'] == template and idx < len(points),
                        'activity_npc_refresh_npc', template)
                actors.append((template, points[idx]))
            result[key] = tuple(actors)
        return result

    def _index(self):
        r = self.tw.rows
        # No script evaluation: a match requires a literal argument and a
        # corresponding immutable index. Do not mix an old id with a new shop.
        for n, v in self.modes.items():
            goto = r['goto_btn_config'].get(v.get('goto_id'), {})
            action = goto.get('exec_func', '')
            idx = _literal_shop(action)
            if idx and idx not in self.shops:
                if idx in self.sale_index:
                    self.shop_modes[n].add(idx)
                if idx in r['festival_rebate_data_index']:
                    self.rebates[n].add(idx)
            if action == 'G.service.festival_shop.open_festival_rebate_ui()':
                # SERVER_DRAFT_POLICY: 2018 spring event uses the first
                # festival's rebate index only when both IDs actually exist.
                if n in self.entrances[1]['activity_id'] and 1 in r['festival_rebate_intro']:
                    self.rebates[n].add(1)
            if action.startswith('G.service.cloth_lottery.'):
                # Exact calendar match disambiguates repeated historical panels.
                for i, cfg in r['cloth_lottery_config'].items():
                    if _same_dates(cfg, v) and cfg['suiji_reward'] in r['rewards']:
                        self.lottery[n].append(i)
            if 'FESTIVAL_TAQING_NEW_MAIN' in action or 'show_taqing_new_main(' in action:
                self.tokens[n].update(i for i, cfg in r['token_exchange_setting'].items()
                                      if _same_dates(cfg, v))
            if 'FESTIVAL_BOX' in v.get('related_ui', ()):
                for i, info in r['festival_box_data'].items():
                    if info['award_stuff_id'] in r['stuff_items']:
                        self.boxes[n] = info['award_stuff_id']
            for seq in v.get('duiying_renwu', ()):
                if self.task_choices(seq):
                    self.loops[n].add(seq)
        for shop, v in self.shops.items():
            mode = v['activity_no']
            if mode not in self.modes:
                continue
            if v['data_index'] in self.sale_index:
                self.shop_modes[mode].add(shop)
            if v['data_index'] in r['festival_rebate_data_index']:
                self.rebates[mode].add(v['data_index'])
            linked = v.get('related_dhshop_id')
            if linked in self.shops and self.shops[linked]['activity_no'] in self.modes:
                if self.shops[linked]['data_index'] in self.sale_index:
                    self.shop_modes[mode].add(linked)
        for key, v in r['exchange_activity'].items():
            self.exchanges[v['activity_id']].add(key)
        for key, v in r['festival_commit'].items():
            if v.get('switch') and v['refresh_term'] == 0:
                self.commits[v['festival_activity']] = key
        for key, v in r['festival_common_compose_config'].items():
            self.compose[v['festival_id']] = key
        for key, v in r['festival_circle_exchange'].items():
            # 914 is absent even though it is not one of the nine direct
            # entrance gaps. Never synthesize a mode from an accessory table.
            if v['activity'] in self.modes:
                self.circles[v['activity']] = key
        # festival_activity_shop_service:1218–1222/1252–1261 uses zxtx
        # for display. A pool is usable only with an unambiguous sale,
        # a matching item_box and actual weighted rewards. Never reclassify
        # all ordinary boxes just because a festival shop also sells them.
        offers = {}
        for shop in set().union(*self.shop_modes.values()):
            idx = self.shops.get(shop, {}).get('data_index', shop)
            for sid in self.sale_index[idx]['stuffs']:
                offers[sid] = idx
                no = self.sales[sid]['stuff_no']
                item = r['stuff_items'].get(no, {})
                pool = item.get('item_box')
                reward = r['rewards'].get(pool, {})
                if not reward.get('zxtx_stuff_no') or not reward.get('random_stuff_list'):
                    continue
                _expect(item.get('related_box_num') == (pool,) and reward['id'] == pool
                        and self.box_shops.get(no, idx) == idx, 'festival_sale', sid)
                self.box_shops[no] = idx
                if reward.get('reward_provide_type'):
                    # datam_misc.check_line_reward_state:675–685
                    self.line_boxes.add(no)
        # A pack with no item_box can still resolve to the very same pool.
        # Use fixed_stuff, never the label (e.g. "香雪宝匣*100").
        for sid, idx in offers.items():
            sale = self.sales[sid]
            no = sale['stuff_no']
            item = r['stuff_items'].get(no, {})
            related = item.get('related_box_num', ())
            if len(related) != 1:
                continue
            contents = r['rewards'].get(related[0], {}).get('fixed_stuff', ())
            if len(contents) != 1 or contents[0][0] not in self.box_shops:
                continue
            inner, lo, hi = contents[0]
            _expect(positive(lo) and lo == hi and self.box_shops[inner] == idx
                    and item.get('item_box', related[0]) == related[0], 'festival_sale', sid)
            if sale.get('auto_use'):
                _expect(sale['auto_use'] == (lo, r['stuff_items'][inner]['item_box']),
                        'festival_sale', sid)
            self.bundles[no] = inner

    def box_shop(self, no):
        return self.box_shops.get(self.bundles.get(no, no))

    def blocked_box(self, no):
        return self.bundles.get(no, no) in self.line_boxes

    def token_inventory(self, stacks, now):
        """Read-only GM view of the original token expiry. This is never an award."""
        from datetime import datetime
        from .day_play import TZ
        # FestivalBoxSaleTab:485–507 sums expired held stacks, not all
        # lifetime drops. These particular rows have absolute end_time.
        table = self.tw.rows['stuff_items']
        counts = Counter()
        for _, stack in stacks:
            if stack['No'] in self.precious:
                counts[stack['No']] += stack['wrap_count']
        result = {}
        for no, count in counts.items():
            end = int(datetime(*table[no]['end_time'], tzinfo=TZ).timestamp())
            result[no] = dict(count=count, end_ts=end, expired=now > end,
                              decompose=list(self.precious[no]))
        return result

    def task_choices(self, sequence):
        row = self.loop.get(sequence)
        if not row or not row.get('index'):
            return ()
        choices = []
        for branch in row['index']:
            for group in branch:
                for idx in group:
                    route = self.tw.rows['loop_task_sequence'].get(idx)
                    if not route:
                        continue
                    for task, weight in zip(route.get('random_task_base', ()),
                                            route.get('appear_ratio', ())):
                        if task in self.tw.rows['tasks'] and weight > 0:
                            choices.append((task, weight))
        return tuple(choices)

    def _capability(self, n, row):
        r = self.tw.rows
        goto = r['goto_btn_config'].get(row.get('goto_id'), {})
        target = ' '.join((row['event_name'], goto.get('page_name', ''),
                           goto.get('exec_func', ''), *row.get('related_ui', ()))).lower()
        if (not row.get('switch') or any(term in target for term in _DISABLED)
                or goto.get('min_level', 0) > 129):
            return Capability(DISABLED, reason='停用玩法、静态开关关闭或超过等级上限')
        if n in self.plugins:
            return Capability(FULL, ('plugin',))
        if row.get('open_func') or row.get('initial_func'):
            return Capability(PLUGIN, reason='需要专用开放条件或初始化逻辑')
        parts = [kind for kind, mapping in (
            ('shop', self.shop_modes), ('exchange', self.exchanges), ('online', r['festival_online_reward']),
            ('task', self.loops), ('commit', self.commits), ('compose', self.compose),
            ('box', self.boxes), ('lottery', self.lottery), ('token', self.tokens),
            ('rebate', self.rebates), ('circle', self.circles)) if mapping.get(n)]
        if row.get('sign_no') in r['festival_activity_signin_reward']:
            parts.append('signin')
        if not parts:
            return Capability(PLUGIN, reason='没有可核验的通用处理器，需注册专用插件')
        partial = ('task', 'shop', 'lottery', 'token', 'compose', 'commit', 'box', 'rebate')
        return Capability(GENERIC if any(k in partial for k in parts) else FULL, tuple(parts))

    def _entrance(self, modes):
        absent = sorted(set(modes) - self.modes.keys())
        if absent:
            return Capability(MISSING, reason='缺少子活动 ' + ', '.join(map(str, absent)))
        children = [self.mode_info[m] for m in modes]
        kinds = tuple(sorted({part for child in children for part in child.components}))
        if all(v.status == FULL for v in children):
            return Capability(FULL, kinds)
        if kinds:
            return Capability(GENERIC, kinds, '只允许明确选择已支持的子活动')
        if any(c.status == DISABLED for c in children):
            return Capability(DISABLED, reason='无可开启的组件，含停用玩法')
        return Capability(PLUGIN, reason='入口依赖尚未注册的专用插件')

    def matrix(self, *, details=False):
        def counts(items):
            return dict(Counter(v.status for v in items.values()))
        result = dict(entrances=counts(self.entrance_info), modes=counts(self.mode_info),
                      missing=sorted(self.missing), npc_batches=sorted(self.spawns),
                      unreferenced=len(self.modes.keys() - {
                          m for v in self.entrances.values() for m in v['activity_id']}))
        if details:
            # Operator-facing dependency checks expose IDs and counts only.
            # A missing reference remains visible; never augment any table.
            r = self.tw.rows
            result['dependencies'] = dict(
                sale_boxes=len(self.box_shops), box_bundles=len(self.bundles),
                unresolved_line_boxes=sorted(self.line_boxes),
                disconnected_circle_modes=[v['activity'] for v in r['festival_circle_exchange'].values()
                                           if v['activity'] not in self.modes],
                missing_shop_modes=[v['activity_no'] for v in self.shops.values()
                                    if v['activity_no'] not in self.modes],
                unresolved_rebate_indices=[v['fanli_id'] for v in r['festival_high_token_rebate'].values()
                                           if v['fanli_id'] not in r['festival_no_2_twid']],
                unverified_tokens=[n for v in r['festival_precious_token_list'].values()
                                   for n in v['tongbao_id'] if n not in self.precious],
                declared_token_limits={i: [v['stuff'], v['stuff_limit_num']]
                                       for i, v in r['festival_rebate_token_declare'].items()},
                preview_counts={i: len(row['id_list'])
                                for i, row in r['festival_box_drop_preview_index'].items()},
                gift_events=sorted(r['festival_activity_give_fkey']),
                extra_entrances=sorted(r['festival_activity_extra_entrance']),
                tabs=len(r['festival_tab_list']), shop_open=sorted(r['festival_shop_open']))
            result['entries'] = {
                n: dict(info.as_dict(), name=self.entrances[n].get('name', ''),
                        start_time=self.entrances[n].get('start_time'),
                        end_time=self.entrances[n].get('end_time'),
                        time_server=self.entrances[n].get('time_server'),
                        modes=list(self.entrances[n]['activity_id']))
                for n, info in self.entrance_info.items()}
            result['activities'] = {
                n: dict(info.as_dict(), name=self.modes[n]['event_name'],
                        shops=sorted(self.shop_modes.get(n, ())))
                for n, info in self.mode_info.items()}
        return result

    def shop_items(self, shop):
        """Local operator lookup. Limits use festival_sale.id, never stuff_no."""
        if not positive(shop) or not any(shop in ids for ids in self.shop_modes.values()):
            raise InvalidPlan('该商店没有对应的节日商品清单')
        idx = self.shops.get(shop, {}).get('data_index', shop)
        return [dict(id=sid, name=self.sales[sid]['name'], limit=self.sales[sid].get('limit'),
                     blocked=self.blocked_box(self.sales[sid]['stuff_no']))
                for sid in self.sale_index[idx]['stuffs']]

    def validate(self, festival, modes):
        if not positive(festival) or festival not in self.entrances:
            raise InvalidPlan('节日入口不存在')
        info = self.entrance_info[festival]
        if not info.supported:
            raise InvalidPlan(info.reason)
        if (type(modes) not in (tuple, list) or not modes or not all(map(positive, modes))
                or len(set(modes)) != len(modes)):
            raise InvalidPlan('请选择不重复的子活动编号')
        for n in modes:
            if n not in self.entrances[festival]['activity_id']:
                raise InvalidPlan(f'入口 {festival} 未引用子活动 {n}')
            child = self.mode_info[n]
            if not child.supported:
                raise InvalidPlan(f'子活动 {n}：{child.reason}')
