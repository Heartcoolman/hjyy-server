"""Owner growth across a real loopback login with the chapter replay guard enabled."""
from hjyy.services import jingmai, secret_book
from hjyy.services.task_items import item_entries
from hjyy.sync.tw_permissions import empty_plans
from .chapter_case import ChapterCase


class BookAndMeridians(ChapterCase):
    async def test_owner_relogs_with_both_bonuses_and_private_bags(self):
        await self.start()

        def materials(state):
            for cls, number in ((jingmai.JingmaiBag, 301705), (secret_book.SecretBookBag, 320001)):
                bag = cls.load(self.world.tw)
                bag.initialize(state)
                bag.grant(state, number, 1)
            return b'materials'

        async with self.client() as c:
            await self.enter(c)
            self.assertEqual(c.properties[jingmai.DATA], empty_plans())
            await self.admin.execute('@lv 30', guid=c.entity.guid)
            await self.delta(c)
            receipt = await self.world.change(c.entity.guid, 'materials', materials)
            bags = await self.delta(c)
            await self.server.db.delivered(receipt)
            before = c.properties['attr']['XIUWEI']
            await self.call(c, 'rpc_secret_book_activate', 320001)
            await self.delta(c)
            self.assertEqual(await self.packet(c, 'rpc_secret_book_operation_back'), [1, 30101, {}])
            book_score = c.properties['attr']['XIUWEI']
            self.assertGreater(book_score, before)
            await self.call(c, 'rpc_jm_unlock', 1, 1001)
            await self.delta(c)
            self.assertEqual(await self.packet(c, 'rpc_jm_unlock'), [0, [1, 1001]])
            saved = c.properties
            self.assertGreater(saved['attr']['XIUWEI'], book_score)
            self.assertEqual(saved[jingmai.DATA][1]['points'][1001]['is_active'], 1)
        await self.wait_empty()
        async with self.client() as c:
            await self.enter(c)
            for key in (jingmai.DATA, secret_book.BOOK_ROOT, jingmai.BAG, secret_book.BAG):
                self.assertEqual(c.properties[key], saved[key])
            self.assertEqual(c.properties['attr']['XIUWEI'], saved['attr']['XIUWEI'])
            for key in (jingmai.BAG, secret_book.BAG):
                (iid, item), = item_entries(bags[key])
                self.assertEqual((item['ID'], item['index'], item['wc']), (iid.encode(), 0, 1))
                self.assertEqual(c.properties[key]['count'], 0)
