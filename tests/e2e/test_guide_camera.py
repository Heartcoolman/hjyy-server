"""An offline automatic prologue with the mobile client's cached-camera sequence."""
import json

from hjyy.sync.schema import View
from .chapter_case import ChapterCase


class GuideCamera(ChapterCase):
    async def test_reports_and_reconnect_never_finish_camera_or_the_first_task(self):
        await self.start()
        async with self.client() as client:
            player = await self.enter(client)
            props = player.actor.properties
            await self.call(client, 'guide_start', 1)  # No opening task yet.
            await client.time_sync()
            self.assertEqual(props.snapshot_root('guides', View.STORE)['count'], 0)
            await self.call(client, 'loading_completed', {})
            await self.delta(client)
            tid = self.tid(client, 15229)
            await self.notice(client, tid, 15229, 7970002)
            await self.packet(client, 'task_play_fetch_animation')
            revision = props.revision
            await self.call(client, 'guide_start', tid)
            await self.call(client, 'guide_start', 1)
            await self.call(client, 'guide_process_step', 1, 154, 1)
            await self.call(client, 'guide_finish', 1)
            await client.time_sync()
            self.assertEqual(props.revision, revision)
            await self.call(client, 'guide_process_step', 1, 1, 1)
            bag = (await self.delta(client))['guides']
            key, = bag.keys() - {'capacity', 'count'}
            self.assertEqual((bag[key]['No'], bag[key]['is_finished']), (1, 0))
            await self.call(client, 'guide_finish', 1)
            await self.call(client, 'guide_process_step', 1, 1, 0)
            completed = (await self.delta(client))['guides']
            self.assertEqual((completed[key]['is_finished'], completed['count']), (1, 1))
            self.assertEqual(await self.packet(client, 'guide_finish_back'), [1])
            self.assertNotIn('guides', props.snapshot(View.OBSERVER))
            await client.time_sync()
        await self.wait_empty()
        async with self.client() as client:
            await self.enter(client)
            self.assertEqual(client.properties['guides'], completed)
            self.assertEqual(self.tid(client, 15229), tid)
            self.assertNotIn('finish_enter_trap', client.properties['tasks_data'][tid.decode()])
            await self.call(client, 'guide_start', 2)
            bag = (await self.delta(client))['guides']
            self.assertEqual({v['No'] for v in bag.values() if isinstance(v, dict)}, {1, 2})
        await self.wait_empty()
        protocol = (self.root / 'logs/protocol.jsonl').read_text()
        events = [e for e in map(json.loads, protocol.splitlines()) if e.get('event') == 'guide_transition']
        self.assertNotIn(tid.decode(), protocol)
        self.assertNotIn(key, protocol)
        self.assertEqual((events[0]['section'], events[0]['prerequisite'], events[0]['result']),
                         (1, 72, 'prerequisite'))
        self.assertNotIn('step', next(e for e in events if e['result'] == 'invalid_step'))
        steps = [e for e in events if 'step' in e]
        self.assertEqual([(e['section'], e['step'], e['phase']) for e in steps],
                         [(1, 1, 'begin'), (1, 1, 'end')])
