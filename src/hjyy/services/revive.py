"""Owner-locked death recovery for TW dead_page_new and state_revive."""
import time

from hjyy.sync.schema import View
from . import battle_effects as buffs
from .combat import finish
from .task_items import NORMAL_BAG, item_entries
from .tw_contracts import sync_event


async def revive(world, player, name, now):
    actor, combat = player.actor, player.combat
    prop = actor.properties
    if (not combat.dead or prop.snapshot_root('attr', View.OWNER)['HP'] != 0
            or not prop.snapshot_root('base', View.OWNER).get('dead_client_info')):
        return 'not_dead'
    tw, scene = world.tw, actor.body.spaceno
    row = tw.get('dead_revive', 1)
    inplace = name == 'revive_inplace'
    if inplace:
        dungeons = getattr(world, 'dungeons', None)
        inst = dungeons.instance_for_player(player) if dungeons is not None else None
        if (inst is not None and inst.boss_in_combat
                and tw.get('scene_info', scene).get('boss_jinzhi_fuhuo') == 3):
            return 'boss_in_combat'
        # dead_page_new._affirm checks one i_revive_item, not a premium balance.
        bag = prop.snapshot_root(NORMAL_BAG, View.OWNER)
        key = next((key for key, item in item_entries(bag)
                    if item['No'] == row['i_revive_item'] and item['wrap_count'] > 0), None)
        if key is None:
            # common/errcode.py ERR_REVIVE_LACK_OF_ITEM.
            await player.session.reply('revive_error', name, 10301, {})
            return 'missing_revive_item'
        pos, yaw = actor.body.position, actor.body.yaw
    else:
        anchor = world.visits.scene(scene)
        pos, yaw = anchor['spawn'], anchor['yaw']
    if player.travel:
        player.travel.limits.destination(pos, yaw)
    effects = combat.effects.copy()
    # common/consts/revive_consts.py REVIVE_BUFF. dead_revive overrides duration.
    buffs.apply(effects, tw, 11, now, scene, duration=row['i_invincible_time'])

    def restore(state):
        if inplace:
            items = state[NORMAL_BAG]
            items[key]['wrap_count'] -= 1
            if not items[key]['wrap_count']:
                del items[key]
        attr = state['attr']
        attr['HP'] = max(1, attr['HP_MAX'] * row['i_hp_ratio'] // 100) if inplace else attr['HP_MAX']
        attr['MP'] = attr['MP_MAX'] * row['i_mp_ratio'] // 100 if inplace else attr['MP_MAX']
        state['base']['dead_client_info'] = {}

    receipt = await combat.commit(world, player, effects=effects, battle=False, target=b'', edit=restore)
    combat.dead = False
    stamp = time.monotonic()
    actor.body.position, actor.body.yaw = pos, yaw
    actor.stop_run(stamp, landing=True)
    if player.travel:
        player.travel.relocate(stamp)
    actor.sync(sync_event('Revive'), dict(pos=list(pos), yaw=float(yaw)))
    await finish(world, player, receipt)
    player.session.log('protocol', event='avatar_revived', method=name, scene=scene)
