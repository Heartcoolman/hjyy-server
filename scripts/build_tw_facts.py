"""Rebuild an evidence index from plain text. No runtime catalog is modified."""
import argparse
from collections import Counter
import json
from pathlib import Path
import re


ROOT = Path(__file__).resolve().parents[1]
RESEARCH = ROOT.parent / 'hjyy-server-research'
MANIFEST = ROOT / ('runtime/backups/com.hjyy.clx-20261221-2345/verify/'
                   'LocalData/Patch/patch_list_android_best_op.txt')
OUTPUT = ROOT / 'runtime/HJYY-Dev/checks/m1g-tour/facts'
HANDOFF = 'HANDOFF_TO_GPT.md'
ENGINE = 'ENGINE_LOGIN_ENTITY_SPEC.md'
PROTOCOL = 'PROTOCOL_SPEC.md'
M1 = 'M1_WORLD_AOI_SPEC.md'
M2 = 'M2_GAMEPLAY_DATA_SPEC.md'
BUILD = '63.1.1.79'
REFERENCE = 'v151.0'
RESOURCE = re.compile(r'[0-9a-f]{2}/[0-9a-f]{32}')
VERSION = re.compile(r'[0-9]+(?:\.[0-9]+){3}')
DATA = 'hexm/client/data/'


def _unique(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError('JSON 含重复键')
        result[key] = value
    return result


def _json(path):
    return json.loads(path.read_text(encoding='utf8'), object_pairs_hook=_unique)


def _line(lines, *anchors):
    matches = [(number, text) for number, text in enumerate(lines, 1)
               if all(mark in text for mark in anchors)]
    if len(matches) != 1:
        raise ValueError(f'需复核文档定位 {anchors[0]}，命中 {len(matches)} 行')
    return matches[0]


def _capture(text, pattern):
    match = re.search(pattern, text)
    if not match:
        raise ValueError('文档字段与已审核的样例不一致，请复核提取规则')
    return match.groups()


def _numbers(text):
    if not re.fullmatch(r'-?\d+(?:\.\d+)?(?:,-?\d+(?:\.\d+)?)*', text):
        raise ValueError('无效的数字序列')
    return [float(v) if '.' in v else int(v) for v in text.split(',')]


def _fields(text, names):
    result = {}
    for key in names.split():
        value, = _capture(text, rf'(?<!\w){key}=(-?\d+(?:\.\d+)?)(?![\w.])')
        result[key] = _numbers(value)[0]
    return result


def _manifest_links(lines):
    """Use only literal path pairs in the public data appendix. Never derive a key."""
    links = {}
    for line, text in enumerate(lines, 1):
        hit = re.fullmatch(r'\| (hexm/(?:client/data|common/property_define)/[\w/]+\.py)'
                           r' \| ([0-9a-f]{2}/[0-9a-f]{32}) \|', text)
        if hit:
            module, key = hit.groups()
            if module in links:
                raise ValueError('附录有重复路径')
            links[module] = (line, key)
    return links


def manifest_index(manifest, links):
    """A listing verifies presence of a key only, never the payload or its active version."""
    if manifest is None:
        return {'status': 'unavailable'}, {}
    wanted = {key: [] for _, key in links.values()}
    resources, versions = set(), set()
    for group in ('file_list_force', 'file_list_optional'):
        if type(manifest.get(group)) is not dict:
            raise ValueError('清单分组缺失')
        for version, entries in manifest[group].items():
            if not VERSION.fullmatch(version) or type(entries) is not dict:
                raise ValueError('清单版本或记录格式未知')
            versions.add(version)
            for key in entries:
                if RESOURCE.fullmatch(key):
                    resources.add(key)
                    if key in wanted:
                        wanted[key].append({'group': group, 'version': version})
    by_module = {}
    for module, (line, key) in links.items():
        by_module[module] = dict(appendix_line=line, entries=sorted(
            wanted[key], key=lambda e: (e['group'], tuple(map(int, e['version'].split('.'))))))
    return dict(status='listed' if BUILD in versions else 'target_missing',
                version_count=len(versions), resource_key_count=len(resources)), by_module


class Evidence:
    def __init__(self, root, manifest):
        self.docs = {file: (root / file).read_text(encoding='utf8').replace('`', '').splitlines()
                     for file in (HANDOFF, ENGINE, PROTOCOL, M1, M2)}
        self.origins = []
        for file, markers in ((HANDOFF, ('目标客户端', 'com.hjyy.clx', BUILD)),
                              (ENGINE, ('研究范围与方法声明', BUILD, REFERENCE)),
                              (PROTOCOL, ('decoded_cn_ref/', '国服', REFERENCE)),
                              (M1, ('适用于本地 Android', 'com.hjyy.clx')),
                              (M2, ('适用于 com.hjyy.clx', '静态研究'))):
            line, _ = _line(self.docs[file], *markers)
            self.origins.append(dict(file=file, line=line))
        summary, self.links = manifest_index(manifest, _manifest_links(self.docs[M2]))
        _, sample = _line(self.docs[M2], 'file_list_force / file_list_optional', '去重后')
        expected, = _capture(sample, r'去重后 ([\d,]+) 个键')
        summary['documented_key_count'] = int(expected.replace(',', ''))
        self.manifest = summary
        self.rows = []

    def add(self, src, table, domain, key, fields, use, note, *, refs=None, kind='tw_static',
            module=None, source_row=None):
        file, line = src
        module = module or DATA + table + '.py'
        source = dict(file=file, line=line, module=module)
        if source_row is not None:
            source['row'] = source_row
        if module in self.links:
            source['manifest'] = self.links[module]
        sample = dict(kind=kind, build=REFERENCE if kind == 'cross_version' else BUILD)
        self.rows.append(dict(domain=domain, table=table, key=key, fields=fields,
                              refs=refs or {}, sample=sample, source=source, use=use, note=note))

    def collect(self):
        self.rows = []
        self.items()
        self.appearance()
        self.scenes()
        self.currency()
        identities = set()
        for row in self.rows:
            identity = row['table'], row['key']
            if identity in identities:
                raise ValueError(f'重复样本 {identity}')
            if not row['fields'].keys() >= row['refs'].keys():
                raise ValueError(f'关联字段缺失 {identity}')
            identities.add(identity)
        return dict(schema_version=1, target_build=BUILD, origins=self.origins,
                    manifest=self.manifest, facts=self.rows)

    def items(self):
        doc = self.docs[M2]
        n, text = _line(doc, '| 背包 | bag_rule.py', '1–4')
        for key in range(1, 5):
            self.add((M2, n), 'bag_rule', 'bag', key, _fields(text, 'initial_num num_cap'),
                     'reference', '类别依次为装备、物品、任务、仓库。未证实实际起始容量。')
        for table, domain, pattern, names, kind, note in (
            ('toy_items', 'item', r'(\d+) 有 if_deduct', 'if_deduct CD wraplimit', 'tw_static',
             '玩具表样本。普通物品模板和实际消耗条件待核。'),
            ('task_stuffs', 'item', r'(\d+) 含 wraplimit', 'wraplimit carry_max_num cycle_max_num',
             'tw_static', '任务物品专用。不能据此推断普通背包或任务条件。'),
            ('equips_old', 'equipment', r'id=(\d+) 有 subtype',
             'subtype school_require level_require durability wraplimit', 'tw_legacy',
             '台服旧表。当前版本可穿装备及属性仍需核实。'),
            ('npcs_fight_template', 'npc', r'(\d+) 有 level', 'level run_move_speed', 'tw_static',
             '战斗模板，未确认模型与放置点。'),
            ('proto_monsters', 'monster', r'共用的 (\d+) 可以查到', 'HP_MAX MP_MAX', 'tw_static',
             '共享原型，不能代替各模板的最终战斗属性。'),
        ):
            n, text = _line(doc, table + '.py', names.split()[0] + '=')
            key, = _capture(text, pattern)
            self.add((M2, n), table, domain, int(key), _fields(text, names), 'reference', note,
                     kind=kind)
        n, text = _line(doc, '| 任务关联 NPC |', 'task_create_npcs.py')
        task, npc = _capture(text, r'(\d+) 对应 \((\d+),\)')
        self.add((M2, n), 'task_create_npcs', 'task', int(task), {'npc_list': [int(npc)]},
                 'lookup', '只有关联编号，没有坐标。', refs={'npc_list': 'npc'})
        n, text = _line(doc, '旧装备 1,627', '缺 skill_list')
        prototype, incomplete = _capture(text, r'prototype_id 全为 (\d+)，且 (\d+)')
        self.add((M2, n), 'npcs_fight_template', 'npc', int(incomplete),
                 {'prototype_id': int(prototype)}, 'incomplete', '缺少 skill_list。',
                 refs={'prototype_id': 'monster'})

    def appearance(self):
        doc = self.docs[M1]
        head, _ = _line(doc, '| 门派编号 |', 'model_id_login')
        for n in range(head + 2, head + 12):
            school, bodies, models = _capture(
                doc[n - 1], r'^\| (\d+) \| [^|]+ \| ([\d、]+) \| ([\d、]+) \|$')
            bodies, models = ([int(i) for i in seq.split('、')] for seq in (bodies, models))
            if len(bodies) != len(models) or len(set(bodies)) != len(bodies):
                raise ValueError('门派体型与模型不配对')
            self.add((M1, n), 'school_show', 'school', int(school),
                     {'bodytype': bodies, 'model_id_login': models}, 'compare',
                     '按原始位置配对，模型号不是服装号。', refs={'model_id_login': 'model'})
        n, text = _line(doc, 'init_cloth_color_data.py', '网格资源路径')
        count, = _capture(text, r'init_cloth_color_data.py 以 (\d+) 个网格')
        self.add((M1, n), 'init_cloth_color_data', 'clothing', None, {'mesh_count': int(count)},
                 'schema_only', '只有网格数量，缺外观号和有效染色参数。')
        n, text = _line(self.docs[M2], '| Avatar 外观 |', 'EquipViews.VALUE_TYPE')
        self.add((M2, n), 'equip_views', 'clothing', None, _fields(text, 'index standing_version'),
                 'schema_only', '默认隐藏武器标志为假。部位索引与染色列表的内容仍待核。',
                 module='hexm/common/property_define/other_avatar/equip_views.py')
        n, _ = _line(doc, '其他构建的字段参考', 'cloth,face_info,init_cloth_color')
        self.add((M1, n), 'creation_fields', 'clothing', None, {}, 'exclude',
                 '另一构建的创角分支出现 cloth 与 init_cloth_color，不证明台服外观号。',
                 kind='cross_version', module='decoded_cn_ref/login_service')

    def scenes(self):
        doc = self.docs[M1]
        n, text = _line(doc, 'data/avatar_birth.py', 'char_pos=')
        number, pos, yaw = _capture(text, r'instance=(\d+)、char_pos=\(([^)]+)\)、char_yaw=([\d.]+)')
        scene = int(number)
        self.add((M1, n), 'avatar_birth', 'birth', _fields(text, 'id')['id'],
                 dict(instance=scene, char_pos=_numbers(pos), char_yaw=float(yaw)),
                 'compare', '近景候选，未确认正式出生点。', refs={'instance': 'scene'})
        count, serial, npc, pos = _capture(
            text, r'npc\.py 有 (\d+) 行，serial_id=(\d+) 的 npc_no=(\d+) 位于 \(([^)]+)\)')
        self.add((M1, n), 'spaces', 'scene', scene, dict(npc_count=int(count)), 'lookup',
                 '场景表中的放置记录数量。', module=f'{DATA}spaces/s{scene}/npc.py')
        self.add((M1, n), f'spaces/s{scene}/npc', 'placement', int(serial),
                 dict(scene=scene, npc_no=int(npc), position=_numbers(pos)),
                 'compare', '原表的放置点，不等于完整 NPC 模板。',
                 refs={'scene': 'scene', 'npc_no': 'npc'})
        n, text = _line(doc, '第二个离线样本', 'rebirth_time=')
        scene, npcs, monsters = _capture(text, r's(\d+) 有 (\d+) 行 NPC 与 (\d+) 行怪物')
        scene = int(scene)
        self.add((M1, n), 'spaces', 'scene', scene,
                 dict(npc_count=int(npcs), monster_count=int(monsters)), 'lookup',
                 '放置记录数，不代表当前可见数量。', module=f'{DATA}spaces/s{scene}/')
        for domain, names in [('npc', 'is_loaded rebirth_type rebirth_time'),
                              ('monster', 'orientation is_loaded')]:
            serial, number, pos, tail = _capture(
                text, rf'{domain}\[(\d+)\] 指向 (\d+)，坐标 \(([^)]+)\)，([^。]+)')
            key = domain + '_no'
            self.add((M1, n), f'spaces/s{scene}/{domain}', 'placement', int(serial),
                     {key: int(number), 'scene': scene, 'position': _numbers(pos),
                      **_fields(tail, names)}, 'lookup', '放置点不能据此用作出生点或常驻刷新。',
                     refs={'scene': 'scene', key: domain})
        n, text = _line(doc, 'data/scene_teleport_list.py', 'teleport_to_list=')
        src, a, dst, b = map(int, _capture(text, r'场景 (\d+) 索引到 (\d+)，将 (\d+) 索引到 (\d+)'))
        for scene, point in ((src, a), (dst, b)):
            self.add((M1, n), 'scene_teleport_list', 'scene', scene, dict(teleport_no=point),
                     'lookup', '原表场景索引，尚未验证通行。', refs={'teleport_no': 'teleport'})
        yaw, height = _capture(text, r'两者 orientation=([-\d.]+)、高度 (\d+)')
        dest, = _capture(text, r'teleport_to_list=\((\d+),\)')
        for point in (a, b):
            pos, radius = _capture(text, rf'{point} 的位置为 \(([^)]+)\)，半径 (\d+)')
            fields = dict(position=_numbers(pos), radius=int(radius),
                          orientation=float(yaw), height=int(height))
            refs = {}
            if point == a:
                fields['teleport_to_list'] = [int(dest)]
                refs['teleport_to_list'] = 'teleport'
            self.add((M1, n), 'teleport_info', 'teleport', point, fields, 'lookup',
                     '只见一条单向连接，未推断回程。', refs=refs)
        src, dest, path = _capture(text, r'例如 (\d+) 到 (\d+) 取 \(([\d,]+)\)')
        self.add((M1, n), 'connected_spaces', 'scene', int(src),
                 dict(to_space_id=int(dest), path=_numbers(path)), 'lookup',
                 '路径不提供坐标。', refs={'to_space_id': 'scene'})

    def currency(self):
        doc = self.docs[M2]
        n, text = _line(doc, 'goods_no', 'prop_equip_no=', 'npcshop_items.py')
        ordinal, = _capture(text, r'第 (\d+) 行')
        names = 'prop_equip_no npcshop_np currency_type price limit_max limit_time skip'
        fields = _fields(text, names)
        self.add((M2, n), 'npcshop_items', 'goods', None, fields,
                 'reference', '行序未证实为 goods_no。只有物品或装备引用，支付路径待核。',
                 source_row=int(ordinal),
                 refs={'prop_equip_no': 'item_or_equipment', 'currency_type': 'currency'})
        n, text = _line(doc, 'wealth_token_definition.py', '显示名依次为')
        lo, hi, names = _capture(text, r'(\d+)–(\d+) 的显示名依次为([^。]+)')
        for key, name in zip(range(int(lo), int(hi) + 1), names.split('、'), strict=True):
            self.add((M2, n), 'wealth_token_definition', 'currency', key, {}, 'display_only',
                     f'{name}。未确认对应的余额字段。')
        n, text = _line(doc, 'avatar/player_base.py:18–28', '整数 0')
        names, = _capture(text, r'exp, (.+?) 等初值为整数 0')
        self.add((M2, n), 'player_base', 'balance', None,
                 dict.fromkeys(names.split(', '), 0), 'schema_only',
                 '各字段仅本人可见，初值不等于发放规则。',
                 module='hexm/common/property_define/avatar/player_base.py')
        for table, domain, key in (('daibi_exchange_list', 'exchange', 'token_no'),
                                   ('formation_item_to_currency', 'item', 'currency_type')):
            n, text = _line(doc, table + '.py', '如 ')
            number, target = _capture(text, r'如 (\d+) → (\d+)')
            self.add((M2, n), table, domain, int(number), {key: int(target)}, 'lookup',
                     '只确认关联，不能按同号归入通用币种。', refs={key: 'currency_reference'})
        n, text = _line(self.docs[M1], '频道配置', 'tongbi_fenduan=')
        world, local, host = map(int, _capture(text, r'(\d+) 为世界、(\d+) 为当前、(\d+) 为单服'))
        levels, = _capture(text, r'lv_fenduan 均为 \(([\d,]+)\)')
        cd1, cd2 = _capture(text, r'cd_fenduan 分别为 \(([\d,]+)\) 和 \(([\d,]+)\)')
        costs, = _capture(text, r'tongbi_fenduan=\(([\d,]+)\)')
        for channel, cd in ((world, cd1), (local, cd2), (host, None)):
            fields = dict(lv_fenduan=_numbers(levels), cd_fenduan=_numbers(cd)) if cd else {}
            if channel == world:
                fields['tongbi_fenduan'] = _numbers(costs)
            self.add((M1, n), 'chat_channel_params', 'channel', channel, fields,
                     'reference', '静态分段。未确认等级边界、币种字段及实际扣款时机。')


def lookup(catalog, number, domain=None):
    """Search keys and explicit foreign keys. Prices, coordinates and counts are not IDs."""
    if type(number) is not int or number < 0:
        raise ValueError('编号须为非负整数')
    hits = []
    for row in catalog['facts']:
        roles = []
        if row['key'] == number and domain in (None, row['domain']):
            roles.append('key')
        for field, target in row['refs'].items():
            values = row['fields'][field]
            values = values if type(values) is list else [values]
            if domain in (None, target) and number in values:
                roles.append(field)
        if roles:
            hits.append({**row, 'matched_as': roles})
    return hits


def local_lookup(report, number, domain=None):
    tables = {'npcs': 'npc', 'scenes': 'scene', 'items': 'item', 'views': 'clothing',
              'colors': 'color', 'schools': 'school', 'placements': 'placement'}
    return [r for r in report['checks'] if r['key'] == number
            and (domain is None or tables.get(r['table']) == domain)]



def _index(rows, key='id'):
    result = {}
    for row in rows:
        number = row.get(key)
        if type(number) is not int or number in result:
            raise ValueError(f'编号无效或重复 {key}')
        result[number] = row
    return result


def _equal(left, right):
    if type(left) is not type(right):
        return False
    if type(right) is list:
        return len(left) == len(right) and all(_equal(a, b) for a, b in zip(left, right))
    return left == right


def audit(catalog, world, schools, wardrobe):
    """Compare only documented fields. A comparison never approves a row for runtime use."""
    facts = catalog['facts']
    known = {(r['table'], r['key']): r for r in facts if r['sample']['kind'] == 'tw_static'}
    checks = []
    problems = []
    for file, doc in [('world.json', world), ('tw_school_models.json', schools)]:
        if doc.get('build') != catalog['target_build']:
            problems.append(dict(file=file, issue='different_build'))

    def record(file, table, key, status, ref=None, actual=None, expected=None, note=None):
        result = dict(file=file, table=table, key=key, status=status)
        if ref is not None:
            result['source'] = {k: ref['source'][k] for k in ('file', 'line')}
        if expected:
            result['compared'] = list(expected)
            mismatch = [k for k, v in expected.items() if not _equal(actual.get(k), v)]
            if mismatch:
                result.update(status='mismatch', different=mismatch)
        if note:
            result['note'] = note
        checks.append(result)

    expected = {r['key']: r for r in facts if r['table'] == 'school_show'}
    actual = _index(schools['schools'], 'school')
    for school in sorted(actual.keys() | expected.keys()):
        row = expected.get(school)
        record('tw_school_models.json', 'schools', school, 'match' if row else 'unverified',
               row, actual.get(school, {}), row['fields'] if row else None)

    for table, rows in world['tables'].items():
        for key, row in _index(rows).items():
            status, ref, compared, note = 'unverified', None, {}, None
            if row.get('test_only') is True:
                status = 'test_only'
            if table == 'scenes' and key == 74:
                ref = known['avatar_birth', 1]
                compared = dict(id=ref['fields']['instance'], spawn=ref['fields']['char_pos'],
                                yaw=ref['fields']['char_yaw'])
                status = 'match'
                note = '只核对场景、出生候选点和朝向。'
            elif table == 'scenes' and key == 2104:
                ref = known['spaces/s2104/npc', 3]
                compared = dict(spawn=ref['fields']['position'])
                note = '仅位置与 NPC 样本相同。玩家入口和朝向未确认。'
            elif table == 'placements' and row.get('scene') == 74 and row.get('serial') == 1:
                ref = known['spaces/s74/npc', 1]
                compared = dict(npc=ref['fields']['npc_no'], position=ref['fields']['position'])
                status = 'match'
                note = '仅按原场景和放置号核对编号、坐标。'
            elif table == 'npcs':
                found = lookup(catalog, key, 'npc')
                if found:
                    ref = found[0]
                    status = 'reference_only'
                    note = '只核对出现过的编号，缺完整模板。'
                elif key == 15147:
                    note = '服务端本地记录见 docs/m1_framework.md 第 80 行，五份规格未独立给出原行。'
            elif table == 'world_chat':
                ref = known['chat_channel_params', 3]
                compared = dict(channel=ref['key']) if 'channel' in row else dict(
                    gold=ref['fields']['tongbi_fenduan'][0])
                note = '核对频道引用或旧版首段数值。最低等级与扣款字段另查安卓实测。'
            record('world.json', table, key, status, ref, row, compared, note)

    state = 'test_only' if wardrobe.get('test_only') is True else 'unverified'
    if state != 'test_only':
        problems.append(dict(file='wardrobe.json', issue='test_only_missing'))
    bag = wardrobe['bag']
    ref = known['bag_rule', 2]
    record('wardrobe.json', 'bag', bag['kind'], state, ref, bag,
           dict(kind=ref['key'], capacity=ref['fields']['initial_num']),
           '容量只对照读表样例。')
    for table in ('items', 'views', 'colors'):
        for key in _index(wardrobe[table]):
            record('wardrobe.json', table, key, state, note='本地自定义编号，不作台服事实。')

    manifest = catalog['manifest']
    if manifest['status'] != 'listed':
        problems.append(dict(issue=manifest['status']))
    if manifest.get('resource_key_count') != manifest['documented_key_count']:
        problems.append(dict(issue='resource_count_unverified'))
    groups = {}
    for fact in facts:
        source, sample = fact['source'], fact['sample']
        kind = sample['kind']
        if kind != 'tw_static':
            reason = kind
        elif 'manifest' not in source:
            reason = 'no_link'
        else:
            versions = {e['version'] for e in source['manifest']['entries']}
            if not versions:
                reason = 'not_listed'
            elif versions != {BUILD}:
                reason = 'other_patch_revisions'
            else:
                continue
        groups.setdefault(reason, set()).add(fact['table'])
    gaps = {reason: sorted(tables) for reason, tables in sorted(groups.items())}
    return dict(schema_version=1, target_build=catalog['target_build'], manifest=manifest,
                fact_count=len(facts), samples=dict(Counter(r['sample']['kind'] for r in facts)),
                version_gaps=gaps, issues=problems, checks=checks,
                counts=dict(Counter(r['status'] for r in checks)),
                excluded=['rpc_names.json'],
                notes=['清单只核对已知路径的存在和列出版本，无法证明实际安装的小版本。',
                       '台服旧表与另一构建分开列出。未找到可直接用于台服的服装编号。',
                       '引用编号不代表存在完整物品、装备或 NPC 模板。',
                       '报告只核对注明的字段。未核对字段、业务启用与客户端表现另行验证。'])


def wardrobe_path(data):
    fixture = data.parent / 'tests/fixtures/wardrobe.json'
    return fixture if fixture.is_file() else data / 'wardrobe.json'


def build(research=RESEARCH, manifest=MANIFEST, data=ROOT / 'data'):
    listing = _json(manifest) if manifest is not None and manifest.is_file() else None
    catalog = Evidence(research, listing).collect()
    if listing is not None:
        catalog['manifest']['file'] = manifest.name
    report = audit(catalog, _json(data / 'world.json'), _json(data / 'tw_school_models.json'),
                   _json(wardrobe_path(data)))
    return catalog, report


def _text(value):
    return json.dumps(value, ensure_ascii=False, indent=2, sort_keys=True, allow_nan=False) + '\n'


def publish(directory, catalog, report):
    files = {directory / 'candidates.json': _text(catalog),
             directory / 'report.json': _text(report)}
    directory.mkdir(exist_ok=True, parents=True)
    for path, text in files.items():
        if path.exists() and path.read_text(encoding='utf8') != text:
            raise ValueError(f'已有不同内容的报告，保留原文件 {path.name}')
    for path, text in files.items():
        if not path.exists():
            with path.open('x', encoding='utf8') as stream:
                stream.write(text)


def main():
    parser = argparse.ArgumentParser(description='对照本地规格和台服文字清单，只读核验数字来源')
    parser.add_argument('--research', type=Path, default=RESEARCH)
    parser.add_argument('--manifest', type=Path, default=MANIFEST)
    parser.add_argument('--lookup', type=int, help='按正向键和明确的关联编号查找')
    parser.add_argument('--domain', help='限制编号类别，如 npc、item、currency')
    parser.add_argument('--write', action='store_true', help='在独立检查目录生成候选和核对报告')
    parser.add_argument('--output', type=Path, default=OUTPUT, help='配合 --write 指定新目录')
    args = parser.parse_args()
    if args.domain and args.lookup is None:
        parser.error('--domain 需要 --lookup')
    try:
        catalog, report = build(args.research, args.manifest)
        if args.write:
            publish(args.output, catalog, report)
        if args.lookup is not None:
            hits = lookup(catalog, args.lookup, args.domain)
            local = local_lookup(report, args.lookup, args.domain)
            print(_text(dict(number=args.lookup, facts=hits, local_checks=local)), end='')
        else:
            print(_text({k: v for k, v in report.items() if k != 'checks'}), end='')
        return int(bool(report['issues'] or report['counts'].get('mismatch')))
    except (ValueError, KeyError, OSError, TypeError, IndexError) as exc:
        parser.error(str(exc))


if __name__ == '__main__':
    raise SystemExit(main())
