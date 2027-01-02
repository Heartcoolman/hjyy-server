"""Owner-locked death recovery for TW dead_page_new and state_revive."""
import time

from hjyy.sync.schema import View
from . import battle_effects as buffs
from .combat import finish, monster_manager
from .task_items import NORMAL_BAG, item_entries
from .tw_contracts import sync_event


async def commit_damage(world, player, now, effects, hurt, *, fatal, pools=None,
                        operation=None, extra_commit=None, wear=None):
    """One owner revision for damage, death, wear, mount, jump and consumables.

    Server-only draft. Delay all movement events and combat cancellation until
    the same storage transaction as dead_client_info has actually succeeded.
    """
    actor, state, tw = player.actor, player.combat, world.tw
    if fatal:
        effects = buffs.active(effects, now, actor.body.spaceno, battle=False, death=True)
    air = getattr(player, 'air', None)
    jumping = bool(air and air.jump_state)
    riding = False

    def edit(data):
        nonlocal riding
        hurt(data)
        if not fatal:
            return
        from . import mounts, qinggong, recovery
        recovery.cancel_on_death(data, tw)
        riding = data.get('mount', {}).get('is_riding', False)
        if riding:
            mount, owned = data['mount'], data['mounts_data']
            mounts._clear(mount, owned)
            data['attr'].update(mounts._speeds(tw, mount, owned))
        if jumping and 'jump' in data:
            attrs, jump = data['attr'], data['jump']
            jump.update(JP=qinggong.current_jp(jump, attrs['QINGGONG_VALUE'], now),
                        JP_resume_ts=float(now), JP_resume_accelerated_speed=0.,
                        JP_resume_speed=qinggong.resume_speed(tw, data['base']['school'], attrs, 0, False))

    receipt = await state.commit(world, player, now=now, effects=effects, death=fatal, pools=pools,
                                 realtime=not fatal, roots=('attr',), wear=wear,
                                 battle=not fatal, target=b'' if fatal else None, edit=edit,
                                 manual=False if fatal else None, operation=operation, extra_commit=extra_commit)
    if not fatal:
        return receipt
    state.dead = True
    state.fields.clear()
    state.stop(player, now)
    state.replaced_skills.clear()
    state.common_id, state.common_end = None, 0
    getattr(player, 'b1_skill_runtime', {}).pop('hold', None)
    stamp = time.monotonic()
    if air:
        air.cancel(player, stamp)
        if jumping:
            air.jump_state, air.glide_until, air.speed_limit = 0, 0., None
            if hasattr(air, 'consume_ended_jump'):
                air.consume_ended_jump()
            event = sync_event('JumpEnd')
            actor.sync(event, {'jump_state': 0}, owner=False)
            if hasattr(world, 'p11_team'):
                world.p11_team.jump(player, event, {'jump_state': 0})
    if riding:
        from . import p10_scene
        p10_scene.local(world, player).navigating = 0
        local = getattr(player, 'b3_scene_runtime', {})
        local.pop('boost_mount', None)
        local.pop('flight_mount', None)
        actor.sync(sync_event('RideDown'), {})
    actor.activity.finish(cancelled=True)
    actor.stop_run(stamp, landing=True)
    # Clear this owner's aggro immediately, including a death/revive pair
    # received before the next monster tick.
    manager = monster_manager(world, player)
    inst = manager.instance_for_player(player) if manager else None
    mobs = (manager.private_monster_pool(inst) if inst else
            (*getattr(world, 'monsters', {}).values(), *player.view.private_monsters.values()))
    for mob in mobs:
        body = mob.body
        if (actor.guid in body.hate or body.target == actor.entity.wire_id
                or getattr(body, 'taunt_by', None) == actor.guid):
            body.select_target(world, now)
            body.publish(mob)
    if jumping:
        await player.session.reply('rpc_client_jump_on_syn_info')
    return receipt


async def revive(world, player, name, now, *, guild_point=None):
    actor, combat = player.actor, player.combat
    prop = actor.properties
    if (not combat.dead or prop.snapshot_root('attr', View.OWNER)['HP'] != 0
            or not prop.snapshot_root('base', View.OWNER).get('dead_client_info')):
        return 'not_dead'
    tw, scene = world.tw, actor.body.spaceno
    row = tw.get('dead_revive', 1)
    inplace = name == 'revive_inplace'
    dungeons = getattr(world, 'dungeons', None)
    inst = dungeons.instance_for_player(player) if dungeons is not None else None
    if inplace:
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
    elif inst is not None:
        pos, yaw = dungeons._wipe_spawn_point(inst, player)
    else:
        anchor = world.visits.scene(scene)
        pos, yaw = guild_point or anchor['spawn'], anchor['yaw']
    await _restore(world, player, now, name, pos, yaw, row['i_invincible_time'],
                   row['i_hp_ratio'] if inplace else 100, row['i_mp_ratio'] if inplace else 100,
                   key if inplace else None)


async def revive_ally_locked(world, caster, ally, now, *, hp_ratio=50, mp_ratio=50,
                             invincible_sec=3.0):
    """Combat revive for a downed same-scene party member; consumes no item."""
    if not ally.combat.dead:
        return False
    actor = ally.actor
    if actor.body.spaceno != caster.actor.body.spaceno:
        return False
    await _restore(world, ally, now, 'skill_revive', actor.body.position, actor.body.yaw,
                   invincible_sec, hp_ratio, mp_ratio)
    return True


async def _restore(world, player, now, name, pos, yaw, duration, hp_ratio, mp_ratio, debit=None):
    """dead_revive[1] or hit_points[31001] supplies the actual protection interval."""
    from hjyy.entities.player_avatar import apply_local_pose_locked
    actor, combat = player.actor, player.combat
    travel = getattr(player, 'travel', None)
    if travel:
        travel.limits.destination(pos, yaw)
    scene = actor.body.spaceno
    effects = buffs.active(combat.effects, now, scene, battle=False)
    buffs.apply(effects, world.tw, 11, now, scene, duration=duration)

    def restore(state):
        if debit is not None:
            items = state[NORMAL_BAG]
            items[debit]['wrap_count'] -= 1
            if not items[debit]['wrap_count']:
                del items[debit]
        attr = state['attr']
        attr['HP'] = max(1, attr['HP_MAX'] * hp_ratio // 100)
        attr['MP'] = attr['MP_MAX'] * mp_ratio // 100
        state['base']['dead_client_info'] = {}

    receipt = await combat.commit(world, player, now=now, effects=effects, battle=False,
                                  target=b'', manual=False, edit=restore)
    combat.dead = False
    await apply_local_pose_locked(world, player, pos, yaw, time.monotonic(), source=name)
    actor.sync(sync_event('Revive'), dict(pos=list(pos), yaw=float(yaw)))
    await finish(world, player, receipt)
    player.session.log('protocol', event='avatar_revived', method=name, scene=scene)
