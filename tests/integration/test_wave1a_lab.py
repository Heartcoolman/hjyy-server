"""Isolated fresh runs, real account creation and charge RPC. server-only draft."""
import argparse
from dataclasses import replace

from hjyy.sync.schema import View
from scripts import serve_lab
from tests.e2e import test_wave_p4
from tests.e2e.chapter_case import ChapterCase


class Opening(ChapterCase):
    request = test_wave_p4.WaveP4.request

    def setUp(self):
        super().setUp()
        self.lab = self.root.resolve() / 'HJYY-Dev'
        keys = self.lab / 'server/keys'
        keys.mkdir(parents=True)
        for name in ('private.pem', 'public.pem'):
            (keys / name).touch()  # lab_config only checks existence. Server makes its own test key.
        (self.lab / 'emulator.toml').write_text(
            'users=["test_user_001"]\nport=19001\nspaceno=74\nid_format="base64"\n')
        self.parser = argparse.ArgumentParser()
        serve_lab.add_trial_options(self.parser)

    def config_for(self, *args, resume=None):
        opts = serve_lab.trial_options(self.parser.parse_args(args))
        cfg, _ = serve_lab.lab_config(self.lab, False, catalog_fresh=resume is None,
                                      catalog_resume=resume, **opts)
        return replace(cfg, port=0)

    def test_switches_and_legacy_defaults(self):
        self.assertEqual(serve_lab.trial_settings(self.config_for()),
                         dict(skip_intro=True, trial_charge=True, draft_kill_rewards=True))
        for switch in ('skip_intro', 'trial_charge', 'draft_kill_rewards'):
            cfg = self.config_for('--no-' + switch.replace('_', '-'))
            self.assertEqual([k for k, enabled in serve_lab.trial_settings(cfg).items() if not enabled],
                             [switch])
        with self.assertRaises(ValueError):
            self.config_for('--pure', '--trial-charge')
        with self.assertRaises(ValueError):
            replace(self.config, trial_charge_enabled=True)
        with self.assertRaises(ValueError):
            replace(self.config, draft_kill_rewards=1)

    async def test_pure_is_level_one_without_history_credit_or_charged_assets_and_stays_pure(self):
        self.config = self.config_for('--pure')
        self.assertFalse(any(serve_lab.trial_settings(self.config).values()))
        await self.start()
        async with self.client() as client:
            player = await self.enter(client)
            self.assertEqual(client.map_no, 74)
            state = player.actor.properties.snapshot(View.STORE)
            self.assertEqual(state['base']['level'], 1)
            self.assertEqual(state['base']['exp'], self.world.tw.level_start(1))
            self.assertFalse(state['tasks_finish_map'])
            self.assertFalse(state.get('trial_charge_ts'))
            for key in ('gold', 'silver', 'diamond', 'free_diamond', 'black_coin'):
                self.assertEqual(state['base'].get(key, 0), 0)
            self.assertEqual(client.properties['normal_stuffs_data']['count'], 0)
            response = await self.request(client, 'rpc_get_privateparam', b'h42hmt.60yuanbao')
            self.assertEqual(response['rpc_charge'], [b'privateparam', 259180, {}])
            self.assertEqual(client.properties['base'].get('diamond', 0), 0)
            self.assertFalse(player.actor.properties.has_root('trial_charge_ts'))
        await self.wait_empty()
        self.assertEqual(self.config_for(resume=self.config.runtime.name), self.config)
        with self.assertRaises(ValueError):
            self.config_for('--skip-intro', resume=self.config.runtime.name)

    async def test_charge_without_chapter_skip(self):
        self.config = self.config_for('--no-skip-intro', '--trial-charge', '--no-draft-kill-rewards')
        await self.start()
        async with self.client() as client:
            await self.enter(client)
            self.assertEqual((client.map_no, client.properties['base']['level']), (74, 1))
            pid = 'h42hmt.60yuanbao'
            row = self.world.tw.get('charges', pid)
            response = await self.request(client, 'rpc_get_privateparam', pid.encode())
            self.assertEqual(response['rpc_charge'][:2], [b'charge', 0])
            self.assertEqual(client.properties['base']['diamond'], row['gold'] + row['normal_give'])

    async def test_chapter_skip_without_charge(self):
        self.config = self.config_for('--skip-intro', '--no-trial-charge')
        await self.start()
        async with self.client() as client:
            await self.enter(client)
            self.assertEqual(client.map_no, 7)
            self.tid(client, 6020)
            old = client.properties['base'].get('diamond', 0)
            response = await self.request(client, 'rpc_get_privateparam', b'h42hmt.60yuanbao')
            self.assertEqual(response['rpc_charge'], [b'privateparam', 259180, {}])
            self.assertEqual(client.properties['base'].get('diamond', 0), old)
