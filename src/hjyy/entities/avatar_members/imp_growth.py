"""TW imp_skill_panel, skill_service and skill_upgrade_handler."""
from uuid import uuid4

from hjyy.services import growth
from hjyy.services.movement import movement_delivery
from hjyy.services.stacks import USE
from hjyy.services.task_items import NORMAL_BAG
from hjyy.sync.schema import View
from .registry import Method


async def use_ultimate_locked(world, player, draft, key):
    """The ordinary item handler has already validated the session and instance."""
    no = draft[NORMAL_BAG][key]['No']
    err = growth.use_ultimate_item(draft, world.tw, key)
    if err == growth.OK:
        # server-only draft: skill_detail:390-395 hides single enhancement,
        # juexue_use_tips:48-90 only uses the item. The quick button may
        # disappear with the last pill (skill_force_equip_op:264-280,297-311).
        # Infer settlement here. misc:202-209 requires only stored exp.
        skill = draft['skills']['slot'][9]  # SLOT_BIG_SKILL, validated above
        upgraded = growth.enhance(draft, world.tw, [skill], quick=True) == growth.OK

        def apply(state):
            state['skills'] = draft['skills']
            if key in draft[NORMAL_BAG]:
                state[NORMAL_BAG][key]['wrap_count'] = draft[NORMAL_BAG][key]['wrap_count']
            else:
                del state[NORMAL_BAG][key]
            return b'use_ultimate_item'

        receipt = await world.change_locked(player, uuid4().hex, apply)
    async with movement_delivery(player.session):
        if err == growth.OK:
            await world.flush_owner(player)
        await player.session.reply('rpc_stuff_operation_back', USE, err, {'No': no})
        if err == growth.OK and upgraded:
            # skill_upgrade_handler:110-129 -> skill_detail:260-264.
            await player.session.reply('rpc_skill_manager', 'enhance', growth.OK, {'ID': skill})
    if err == growth.OK:
        await world.app.db.delivered(receipt)


async def upgrade(session, name, args):
    world = session.app.world
    guid = session.entity.guid
    player = world.players.get(guid)
    if not player or player.session is not session:
        return
    async with player.lock:
        if world.players.get(guid) is not player or session.state != 'IN_GAME' or player.pending:
            return
        quick = name == 'skill_quick_enhance'
        draft = player.actor.properties.snapshot(View.OWNER)
        err = growth.enhance(draft, world.tw, args[0], quick=quick)
        data = {}
        if err == growth.OK:
            if quick:
                previous = player.actor.properties.snapshot_root('skills', View.OWNER)
                data['skills'] = {no: draft['skills'][no]['_level'] for no in args[0]
                                  if draft['skills'][no]['_level'] != previous[no]['_level']}
                if len(args[0]) == 1 and args[0][0] in world.tw.rows['skill_intensify']:
                    data['ID'] = args[0][0]
            else:
                data['ID'] = args[0]

            def apply(state):
                state['skills'] = draft['skills']
                if 'gold' in draft['base']:
                    state['base']['gold'] = draft['base']['gold']
                return name.encode('ascii')

            receipt = await world.change_locked(player, uuid4().hex, apply)
        async with movement_delivery(session):
            if err == growth.OK:
                await world.flush_owner(player)
            event = 'quick_enhance_all' if quick else 'enhance'
            await session.reply('rpc_skill_manager', event, err, data)
        if err == growth.OK:
            await session.app.db.delivered(receipt)


ROUTES = {name: Method(upgrade, (1,), 'catalog')
          for name in ('skill_enhance', 'skill_quick_enhance')}
