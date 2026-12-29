"""Local interfaces are simulated. Gameplay inputs come from the TW export only."""
from contextlib import redirect_stderr
from io import StringIO
import json
from pathlib import Path
import shutil
import subprocess
import unittest
from unittest.mock import AsyncMock, MagicMock, patch

from hjyy.config import ROOT
from hjyy.sync.live import CATALOG
from scripts import client_in_audit as audit, phone_wifi as wifi
from tests.unit import requires_archive


class PhoneInterfaces(unittest.IsolatedAsyncioTestCase):
    wire = '192.168.101.109'
    wireless = '192.168.101.189'
    phone = '192.168.101.223'
    network = '192.168.101.0/24'

    def parse(self, *argv):
        args = wifi.parse_args(argv)
        return wifi.listeners(args.host, args.phone, args.subnet)

    def test_single_phone_and_explicit_interfaces_never_expand(self):
        with patch.object(wifi, 'local_ipv4', side_effect=AssertionError):
            self.assertEqual(self.parse('--host', self.wire, '--phone', self.phone),
                             ((self.wire,), self.phone))
            hosts = ('--host', self.wire, '--host', self.wire, '--host', self.wireless)
            self.assertEqual(self.parse(*hosts, '--phone', self.phone),
                             ((self.wire, self.wireless), self.phone))
            self.assertEqual(self.parse(*hosts, '--allow-subnet'),
                             ((self.wire, self.wireless), self.network))
            with self.assertRaises(ValueError):
                self.parse(*hosts, '--phone', self.wireless)

    def test_automatic_interfaces_on_macos_and_linux(self):
        mac = f"""en0: flags=8863<UP,BROADCAST,RUNNING>
    inet {self.wire} netmask 0xffffff00
    inet6 ::1 prefixlen 128
    status: active
en1: flags=8863<UP,BROADCAST,RUNNING>
    inet {self.wireless} netmask 0xffffff00
    inet 10.0.0.2 netmask 0xffffff00
    status: active
en2: flags=8863<UP,BROADCAST>
    inet 192.168.101.8 netmask 0xffffff00
    status: inactive
en3: flags=8802<BROADCAST>
    inet 192.168.101.9 netmask 0xffffff00
"""
        linux = f'1: eth0 inet {self.wire}/24 scope global\n2: wlan0 inet {self.wireless}/24 scope global'
        for system, output in (('darwin', mac), ('linux', linux)):
            with patch.object(wifi.sys, 'platform', system), patch.object(
                    wifi.subprocess, 'check_output', return_value=output):
                expected = ((self.wire, self.wireless), self.network)
                self.assertEqual(self.parse('--host', self.wire, '--allow-subnet'), expected)
                self.assertEqual(self.parse('--subnet', self.network), expected)
                self.assertEqual(self.parse('--subnet', self.network, '--phone', self.phone),
                                 (expected[0], self.phone))

    def test_filter_fails_closed_on_invalid_sources_networks_and_mixed_hosts(self):
        self.assertTrue(wifi._allowed_source(self.phone, self.network))
        self.assertFalse(wifi._allowed_source(self.wire, self.phone))
        for address in ('192.168.101.0', '192.168.101.255', '192.168.102.1', '0.0.0.0',
                        '127.0.0.1', '8.8.8.8', '::ffff:192.168.101.223', 'broken'):
            self.assertFalse(wifi._allowed_source(address, self.network))
            with self.assertRaises(ValueError):
                wifi.listeners([self.wire, address], self.phone)
        for subnet in ('0.0.0.0/0', '8.8.8.0/24', '192.168.100.0/23', '127.0.0.0/24', '10.1.1.1/24'):
            with self.assertRaises(ValueError):
                wifi.listeners(None, subnet=subnet)
            self.assertFalse(wifi._allowed_source(self.phone, subnet))
        with patch.object(wifi, 'local_ipv4', return_value=['10.0.0.2']):
            with self.assertRaises(ValueError):
                wifi.listeners(None, subnet=self.network)
        with redirect_stderr(StringIO()), self.assertRaises(SystemExit):
            wifi.parse_args(['--host', self.wire])

    async def test_bind_all_starts_together_or_closes_partial_bind(self):
        def listener(ip):
            obj = MagicMock()
            obj.__aenter__.return_value = obj
            obj.start_serving = AsyncMock()
            obj.sockets[0].getsockname.return_value = (ip, wifi.PORT)
            obj.sockets = [obj.sockets[0]]
            return obj

        first, second = listener(self.wire), listener(self.wireless)
        with patch.object(wifi.asyncio, 'start_server', side_effect=[first, second]) as start:
            async with wifi.bind_all(None, (self.wire, self.wireless)) as bound:
                self.assertEqual(bound, [(self.wire, 19001), (self.wireless, 19001)])
                self.assertEqual([c.args[1] for c in start.await_args_list], [self.wire, self.wireless])
                self.assertTrue(all(not c.kwargs['start_serving'] for c in start.await_args_list))
                for obj in (first, second):
                    obj.start_serving.assert_awaited_once()
        first = listener(self.wire)
        with patch.object(wifi.asyncio, 'start_server', side_effect=[first, OSError('busy')]):
            with self.assertRaises(OSError):
                async with wifi.bind_all(None, (self.wire, self.wireless)):
                    self.fail('unexpected partial listener')
        first.__aexit__.assert_awaited_once()
        first.start_serving.assert_not_awaited()


class PlayerSelection(unittest.TestCase):
    @unittest.skipUnless(shutil.which('node'), 'requires Node.js for the GM JavaScript')
    def test_old_selection_is_cleared_even_when_another_player_is_first(self):
        source = (ROOT / 'src/hjyy/gm/web/app.js').read_text()
        script = source.replace('  boot();', '  globalThis.gm = {state, postAction, loadPlayers};')
        harness = r"""
const assert = require('node:assert/strict');
const nodes = {};
function node() {
  return {children: [], appendChild(n) {this.children.push(n)}, setAttribute() {},
          replaceChildren(...ns) {this.children = ns}, addEventListener(k, fn) {this[k] = fn}};
}
globalThis.document = {createElement: node, createTextNode: String, querySelectorAll: () => [],
                       getElementById: id => nodes[id] ||= node()};
const storage = new Map();
globalThis.sessionStorage = {getItem: k => storage.get(k), setItem: (k,v) => storage.set(k,v),
                             removeItem: k => storage.delete(k)};
const before = {guid: 1, char_id_hex: 'aa'}, after = {guid: 3, char_id_hex: 'aa'};
const other = {guid: 2, char_id_hex: 'bb'};
let requests = [];
globalThis.fetch = async (url, opts) => {
  requests.push(url);
  if (url === '/api/players') return {ok:true, json:async () => ({data:{players:[other, after]}})};
  assert.equal(url, '/api/action');
  const body = JSON.parse(opts.body);
  assert.equal(body.guid, before.guid);
  assert.equal(body.char_id_hex, before.char_id_hex);
  return {ok:false, status:400, json:async () => ({ok:false, code:'player_session_expired',
          current_guid:after.guid, error:'请重新确认在线角色。'})};
};
(async () => {
  for (const action of ['add', 'preset_growth_lab']) {
    requests = [];
    Object.assign(gm.state, {live:true, view:'catalog', players:[before], selectedGuid:1,
                              playerDump:{}, playerDumpGuid:1, selectionNotice:''});
    await assert.rejects(gm.postAction({action, guid:1, item_no:306001}), /重新确认/);
    assert.deepEqual(requests, ['/api/action','/api/players']);
    assert.equal(gm.state.view,'players');
    assert.equal(gm.state.playerDump,null);
    assert.equal(nodes.detailDrawer.hidden,true);
    assert.match(JSON.stringify(nodes['view-players']), /重新确认/);
    await gm.loadPlayers();
    assert.equal(gm.state.selectedGuid,null);
    assert.deepEqual(gm.state.players,[other, after]);
    assert.equal(requests.length,3);
  }
  assert.equal(storage.size,1);
  assert.ok([...storage.keys()][0].includes(':aa:'));
})().catch(e => {console.error(e); process.exitCode = 1});
"""
        run = subprocess.run(['node', '-'], input=script + harness, capture_output=True,
                             text=True, timeout=10)
        self.assertEqual(run.returncode, 0, run.stderr)


@requires_archive
class ClientInAudit(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.report = audit.audit()

    def test_resources_distinguish_missing_models_from_unresolved_mesh_handles(self):
        self.assertEqual(self.report['build'], '63.1.1.79')
        resources = self.report['resources']
        self.assertEqual([resources[k]['total'] for k in ('ride_data', 'equip_views')], [140, 3306])
        rides = {row['no']: row for row in resources['ride_data']['findings']}
        self.assertEqual(list(rides[166]['special_mode']), [5, 6])
        self.assertTrue(rides[166]['hidden'])
        self.assertNotIn('missing_files', rides[166])
        self.assertEqual(rides[111]['missing_model'], [10122])
        self.assertTrue(resources['equip_views']['no_direct_model_reference'])
        self.assertLess(resources['equip_views']['counts']['missing_model'], 3306)
        tw = audit.TwData.load()
        files = audit.resource_paths(Path(audit.tw_archive.DEFAULT_BACKUP_DIR) / 'resources.list')
        skeleton = tw.get('model', 31110)['skeleton']
        changed = audit.scan_resources(tw, files - {skeleton})
        missing = next(r for r in changed['ride_data']['findings'] if r['no'] == 166)
        self.assertEqual(missing['missing_files'], [skeleton])

    def test_items_partition_every_button_and_keep_partial_groups(self):
        items = self.report['items']
        groups = items['groups']
        self.assertEqual(items['total'], 29427)
        self.assertEqual(sum(g['count'] for g in groups if g['click_button_config']), 28198)
        self.assertEqual(sum(len(g['gaps']) for g in groups), items['counts']['gap'])
        self.assertEqual(len({(g['type'], g['subtype'], g['click_button_config']) for g in groups}),
                         len(groups))
        self.assertTrue(all(items['group_counts'][k] for k in ('handled', 'partial', 'gap')))
        mounts = next(g for g in groups if (g['type'], g['subtype'], g['click_button_config']) == (2, 6, 1611))
        self.assertEqual(mounts['count'], 30)
        self.assertEqual(mounts['handlers']['imp_outfits.permanent_mount'], 28)
        self.assertEqual(len(mounts['gaps']), 2)
        self.assertIn('坐骑', mounts['panels'])
        self.assertIn('技能书和武学', next(g for g in groups if g['example'][0] == 3106012)['panels'])

    def test_controller_calls_are_counted_by_site_and_checked_against_live_routes(self):
        ui = self.report['ui']
        self.assertEqual(ui['modules'], 7729)
        self.assertEqual(sum(ui['counts'].values()), len(ui['calls']))
        self.assertEqual(sum(d['modules'] for d in ui['directories'].values()), ui['modules'])
        self.assertEqual(set(ui['counts']), set(audit.STATUS))
        self.assertIn('rpc_ziwei_doushu_upgrade', ui['names']['implemented'])
        self.assertIn('rpc_couple_jump_set_auto_forbid', {s['rpc'] for s in ui['calls']
                                                         if s.get('missing_from_catalog')})
        dynamic = next(s for s in ui['unresolved'] if 'persona_draw_card' in s['module'])
        self.assertEqual({r['rpc'] for r in dynamic['alternatives']},
                         {'renwuzhi_couple_kick_team', 'renwuzhi_couple_quit_team'})
        self.assertTrue(any(s['rpc'] == 'rpc_shop_buy' and s['first_argument'] == 'SHOP_TYPE_FUBEN'
                            and s['status'] == 'implemented' for s in ui['calls']))

    def test_distinguish_diagnostic_and_formula_readers_and_list_all_shortcuts(self):
        roots = self.report['growth']['roots']
        self.assertEqual(set(roots), set(CATALOG.children))
        self.assertTrue(roots['jingmai_data']['formula'])
        self.assertTrue(roots['renwuzhi_cards']['diagnostics'])
        self.assertTrue(roots['character']['achievement'])
        for root in ('bqk_data', 'dragon_diamond_stuffs_data', 'memory_wuxue',
                     'renwuzhi_cards', 'shenbing_data', 'ziwei_info'):
            self.assertTrue(roots[root]['diagnostics'], root)
            self.assertTrue(roots[root]['formula'], root)
        for root in ('equip_views', 'mounts_data'):
            self.assertTrue(any('recalculate_yayun:' in site for site in roots[root]['yayun']), root)
        self.assertIn('SKILL_ZONGPAI_SCORE', self.report['growth']['leaves']['xiuwei'])
        routes = audit.Registry().current.by_name
        expected = {n for n in routes if any(w in n.lower() for w in ('multi', 'quick', 'batch', 'onekey'))}
        self.assertEqual({r['rpc'] for r in self.report['shortcuts']}, expected)
        json.dumps(self.report, allow_nan=False)
