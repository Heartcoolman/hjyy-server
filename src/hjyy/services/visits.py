"""Short, reversible trips. The persistent character never leaves its home map."""
from dataclasses import replace
from inspect import iscoroutinefunction
import time

from generated import common_pb2 as pb
from hjyy.protocol.entity_id import new_id
from hjyy.sync.schema import View
from . import chapter, chapter_rules, mounts, p9_jianghu_adventure, qinggong, story_engine, world_traps
from .airborne import Airborne
from .movement import Limits, MoveError, Travel, movement_delivery
from .tables import TableError, _freeze
from .tw_data import generation_index
from .visibility import Actor, frame

ARRIVAL_TIMEOUT = 25.0
DEFAULT_RETURN_SCENE = 5


def public_scenes(scenes):
    """TW 63.1.1.79, server-only draft. space_common.is_main_world:1159.

    map_no_to_world_space selects the original map over story copies. Type
    zero alone also includes private rooms, housing and tournament stages.
    SERVER_DRAFT_POLICY: require an outdoor, locatable map with a normal
    resource, resident table or public transport outside competition rules.
    identity_new_choose.xhd_scene identifies the public indoor inn.
    """
    tw = scenes.tw

    def build():
        maps = tw.rows['map']
        worlds = tw.rows['map_no_to_world_space']
        inns = {r['xhd_scene'] for r in tw.rows.get('identity_new_choose', {}).values()}
        available = set()
        for number, row in tw.rows['scene_info'].items():
            map_no = row.get('map_no')
            if (row.get('space_type') != 0 or row.get('is_dungeon') or row.get('is_persona')
                    or row.get('main_scene') or row.get('duration') or row.get('is_team_needed')
                    or worlds.get(map_no, {}).get('space_no') != number):
                continue
            resource = maps.get(map_no, {})
            if resource.get('map_no') != map_no or not resource.get('resources'):
                continue
            if number not in inns and (
                    resource.get('indoor') != 0 or not row.get('pos_find_tag') or row.get('hide_pos')
                    or not (resource.get('is_normal') or f'spaces.s{number}.npc' in tw.rows
                            or row.get('transportable_scene') and not row.get('fight_keep_endurance'))):
                continue
            try:
                scenes.entrance(number)
            except TableError:
                continue
            available.add(number)
        return frozenset(available)
    return generation_index(tw, 'public_scenes', None, build)


def occupied(world, player, owner=None):
    """SERVER_DRAFT_POLICY: an accepted vote or a live queue reserves a player.

    Also check at dispatch, as other members can move between voting and entry.
    Managers use wire ids for teams, character ids for arenas, and actor ids
    for the original duel. Do not compare one kind of id to another.
    """
    from . import lunjian_battle, p11_battlefield as pvp
    pid = player.session.entity.wire_id
    raid = getattr(world, 'dungeons', None)
    if raid and owner is not raid:
        if any(member == pid for member, _ in getattr(raid, '_player_votes', ())):
            return True
        team = getattr(getattr(world, 'teams', None), 'by_member', {}).get(pid)
        if team and team.tid in getattr(raid, '_entering', ()):
            return True
    trial = getattr(world, 'p11_pve', None)
    if trial and owner is not trial and (pid in trial.pending or pid in trial.by_pid):
        return True
    team = getattr(world, 'p11_team', None)
    if team and (pid in team.spar.battles or pid in team.dummy.rooms):
        return True
    if owner != 'arena' and pvp.busy(world, player):
        return True
    duel = lunjian_battle.peek(world)
    guid = player.actor.guid
    return bool(duel and owner is not duel and (guid in duel.queue or guid in duel.by_guid))


class Visits:
    def __init__(self, world):
        self.world = world
        home = world.app.space
        self.home = home.number
        self.instances = {home.number: home.id}

    def routes(self, tables):
        return {r['id']: (tables.get('scenes', r['id']), tables.get('movement', r['id']))
                for r in tables.rows.get('visits', {}).values() if r['home'] == self.home}

    def destinations(self):
        if not self.world.app.config.catalog_items:
            return self.routes(self.world.tables).keys()
        return generation_index(self.world.tw, 'visit_destinations', None, lambda: frozenset(
            n for n in public_scenes(self.world.scenes) if not self.is_dungeon(n)))

    def is_solo_or_duel(self, number):
        if not self.world.app.config.catalog_items:
            return False
        from . import lunjian, p11_battlefield
        return (self.world.piaomiaolu.supported(number) or number in lunjian.arenas(self.world.tw)
                or p11_battlefield.supported(self.world.tw, number)
                or self.world.p11_team.dummy.supported(number)
                or self.world.p11_pve.supported(number))

    def is_dungeon(self, number):
        from . import p11_treasure_guild_war as wars
        from .dungeon import is_child_scene
        return (self.is_solo_or_duel(number)
                or self.world.app.config.catalog_items and number in (wars.CAVE_SPACE, wars.FORCE_SPACE)
                or self.world.dungeons is not None and (self.world.dungeons.supported(number)
                    or self.world.app.config.catalog_items and is_child_scene(self.world.tw, number)))

    def limits_for(self, number):
        """Reuse verified movement limits; never mutate the frozen Tables."""
        tables = self.world.tables
        if number in tables.rows.get('movement', {}):
            return Limits.from_row(tables.get('movement', number))
        if self.is_dungeon(number):
            row = self.world.tw.get('move_speed', 1)
            speeds = [row[k] for k in ('run', 'swim', 'crash', 'riding_run', 'riding_crash',
                                       'boat_speed_normal', 'water_crash')]
            burst = self.world.limits.burst if self.world.limits else 4.0
            return Limits((-3.4e38,) * 3, (3.4e38,) * 3, max(speeds), burst)
        return Limits.from_row(tables.get('movement', self.home))

    def scene(self, number):
        """Resolve story maps without adding diagnostic routes or changing the table generation."""
        world = self.world
        if number in world.tables.rows['scenes'] or not world.app.config.catalog_items:
            return world.tables.get('scenes', number)
        entry = world.scenes.entrance(number)
        if self.is_dungeon(number):
            # Instances are large PvE rooms; keep the whole entrance hall visible
            # to its own subscribers while candidates remain instance-scoped.
            return _freeze(dict(id=number, map_no=entry['map_no'], spawn=entry['entrance'],
                                yaw=entry['yaw'] or 0.0, enter=600.0, leave=650.0))
        return _freeze(dict(id=number, map_no=entry['map_no'], spawn=entry['entrance'],
                            yaw=entry['yaw'] or 0.0, enter=world.scene['enter'], leave=world.scene['leave']))

    async def story_transfer(self, player, dest, xyz, yaw, reason, *, space_id=None):
        # catalog_world uses the same verified move_speed and transport limits
        # for all TW maps. Prefer explicit per-scene limits where present.
        limits = self.limits_for(dest)
        body = replace(player.session.char, spaceno=dest, position=xyz, yaw=yaw)
        return await self._transfer(player, body, limits, reason, space_id=space_id)

    async def dungeon_transfer(self, player, spaceno, space_id, xyz, yaw, reason):
        return await self.story_transfer(player, spaceno, xyz, yaw, reason, space_id=space_id)

    def return_point(self, player, fallback=(DEFAULT_RETURN_SCENE, None, None)):
        """Choose a safe world return outside team dungeons."""
        missing = getattr(getattr(player, 'session', None), 'missing_maps', ())
        # A saved pose only belongs to its original map. Even a rejected
        # entrance must not supply the next candidate's position or heading.
        for number, xyz, yaw in (fallback, (DEFAULT_RETURN_SCENE, None, None), (self.home, None, None)):
            info = self.world.tw.rows.get('scene_info', {}).get(number, {})
            if not info or number in missing or self.is_dungeon(number) or info.get('space_type') == 1:
                continue
            try:
                if xyz is None:
                    entry = self.world.scenes.entrance(number)
                    xyz, yaw = entry['entrance'], entry['yaw']
                yaw = float(yaw or 0.0)
                self.limits_for(number).destination(xyz, yaw)
            except (TypeError, ValueError, OverflowError):
                continue
            return int(number), tuple(float(v) for v in xyz), yaw
        return self.home, tuple(self.world.scene['spawn']), float(self.world.scene['yaw'])

    def _completed_landing(self, player):
        exits = self.world.tables.rows.get('chapter_exits')
        if not exits:
            return None
        props = player.actor.properties
        done = props.snapshot_root(chapter.FINISHED, View.OWNER)
        if not done.get(chapter_rules.END):
            return None
        school = props.snapshot_root('base', View.OWNER)['school']
        if school in exits and all(done.get(n) is True
                                   for n in chapter_rules.route(self.world.tw, school)):
            return exits[school]
        return None

    async def leave_ship(self, player):
        """Once on login or after the final hand-in, never from a movement hint."""
        session, actor = player.session, player.actor
        # Both Android traces finish the task before the final movie starts.
        if (actor.body.spaceno != chapter_rules.SHIP or not player.travel or player.pending
                or (player.story_movie and player.story_movie.number == chapter_rules.END)
                or session.state != 'IN_GAME' or self.world.players.get(actor.guid) is not player
                or player.combat.dead or actor.properties.snapshot_root('attr', View.OWNER)['HP'] <= 0):
            return
        landing = self._completed_landing(player)
        if not landing:
            return
        dest = landing['scene']
        if dest in session.missing_maps:
            session.log('protocol', event='chapter_exit_unavailable', dest=dest)
            return
        scene = self.world.tables.get('scenes', dest)
        body = replace(session.char, spaceno=dest, position=landing['position'], yaw=scene['yaw'])
        limits = Limits.from_row(self.world.tables.get('movement', dest))
        await self._transfer(player, body, limits, 'chapter_exit')

    def _destination(self, player, dest, *, returning=False):
        world, session = self.world, player.session
        if (not player.travel or session.state != 'IN_GAME'
                or world.players.get(player.actor.guid) is not player):
            raise MoveError('visits_unavailable')
        source = player.actor.body.spaceno
        if source == dest:
            raise MoveError('already_here')
        if world.app.config.catalog_items and not returning:
            from . import p10_scene
            if player.pending or player.pending_finish:
                raise MoveError('awaiting_arrival')
            if dest in session.missing_maps:
                raise MoveError('map_unavailable')
            if (player.combat.in_battle or player.combat.forbid_move or occupied(world, player)
                    or p10_scene.engaged(player) or player.story_movie):
                raise MoveError('visits_unavailable')
            routes = self.destinations()
            if (source != self.home and source not in routes
                    or (player.space_id or world.app.space.id) != self.instances.get(source)):
                raise MoveError('unknown_route')
            if dest != self.home:
                if dest not in routes:
                    raise MoveError('unknown_route')
                entry = world.scenes.entrance(dest)
                return (replace(session.char, spaceno=dest, position=entry['entrance'], yaw=entry['yaw'] or 0.0),
                        self.limits_for(dest))
        if dest == self.home:
            # session.char is reserved throughout. Periodic saves and teardown
            # persist that same object's last safe pose, never guest coordinates.
            return session.char, world.limits
        if player.pending:
            raise MoveError('awaiting_arrival')
        # Legacy diagnostic worlds keep their original hub and spoke routes.
        if dest not in self.routes(world.tables):
            raise MoveError('unknown_route')
        if source != self.home and source != (self._completed_landing(player) or {}).get('scene'):
            raise MoveError('unknown_route')
        if dest in session.missing_maps:
            raise MoveError('map_unavailable')
        scene = world.tables.get('scenes', dest)
        limits = Limits.from_row(world.tables.get('movement', dest))
        return replace(session.char, spaceno=dest, position=scene['spawn'], yaw=scene['yaw']), limits

    async def change(self, player, dest, *, reason='console'):
        """The caller holds the player lock, including through the ordered send."""
        if type(dest) is not int:
            raise MoveError('unknown_route')
        # Only internal recovery/instance exits may return while pending or
        # occupied. The console always goes through the public route checks.
        body, limits = self._destination(player, dest, returning=dest == self.home and reason != 'console')
        return await self._transfer(player, body, limits, reason)

    @staticmethod
    def shares_position(tw, source, dest):
        """WorldManager.__change_to_plane:754, scene_info keyed by scene number."""
        rows = tw.rows['scene_info']
        old, new = rows.get(source, {}), rows.get(dest, {})
        return (old.get('map_no') is not None and old['map_no'] == new.get('map_no')
                and any(row.get('no_move_transfer') in (1, 2) for row in (old, new)))

    @staticmethod
    def cancel_arrival(player):
        player.arrival_actions.clear()
        player.arrival_deadline = 0.0
        player.return_unconfirmed = player.retained_transfer = False
        player.arrival_scope = None

    async def _transfer(self, player, body, limits, reason, *, space_id=None):
        dest = body.spaceno
        limits.destination(body.position, body.yaw)
        actor, session, world = player.actor, player.session, self.world
        source = actor.body.spaceno
        info = world.tw.get('scene_info', dest) if world.app.config.catalog_items else {}
        # Only a confirmed, unchanged server pose is safe. A nearby return
        # point, a pending transfer or a provisional flight pose is not.
        retained = (bool(info) and not player.pending and not player.air.active
                    and self.shares_position(world.tw, source, dest)
                    and tuple(actor.body.position) == tuple(body.position))
        # scene_info.is_persona applies to every entry path, including chapter
        # transfers. Never publish a personal room in the public instance map.
        if space_id is None and info and (info.get('is_persona') or (
                dest != self.home and story_engine.drama_scene(world.tw, dest)
                and dest in story_engine.drama_rooms(world.tw))):
            space_id = world.app.codec.wire(new_id())
        if space_id is None:
            if dest not in self.instances:
                self.instances[dest] = new_id()
            space_id = world.app.codec.wire(self.instances[dest])
        # ClientEntity:246–250 creates Space without the pose. WorldLoad:502,564
        # reads avatar.pos, so update the existing owner in the same batch.
        replacement = Actor(actor.entity, actor.properties, body)
        batch = [
            session.entity.rpc('on_teleport_out', dest),
            session.entity.rpc(
                'on_teleport_in', dest, space_id,
                list(map(float, body.position)), float(body.yaw),
            ),
            frame('update_aoi_info', pb.AoiInfo(pos=[replacement.transform()])),
        ]
        if world.app.config.catalog_items:
            await player.combat.save_dirty(world, player)
            await qinggong.tick_locked(world, player, time.monotonic(), interrupted=True, reset_water=True)
            if info.get('fb_riding'):
                await mounts.dismount_locked(world, player)
            else:
                await mounts.check_ground_locked(world, player)
        async with movement_delivery(session):
            await player.view.depart(next(world.epochs))
            player.view.task_npcs = None
            started = time.monotonic()
            await session.conn.send_batch(batch)
        if session.state != 'IN_GAME' or world.players.get(actor.guid) is not player:
            raise MoveError('expired_player')
        now = time.monotonic()
        player.air.cancel(player, now, relocating=True)
        player.air = Airborne()  # A late-height guard only makes sense in its original scene.
        player.story_movie = None
        # The scene number alone cannot distinguish two private copies.
        player.space_id = world.app.codec.parse(space_id)
        replacement.stop_run(now, landing=True)
        player.view.owner.actor = replacement
        player.view.owner.motion = replacement.motion(now)
        player.view.owner.action_cursor = replacement.activity.seq
        player.view.owner.sync_cursor = replacement.stream.cursor
        if world.app.config.catalog_items:
            player.combat.enter_scene(world.tw, dest)
        player.travel = Travel.start(limits, now, anchor=tuple(body.position))
        player.travel.transfer_source = tuple(actor.body.position)
        self.cancel_arrival(player)
        player.transfer_started = started
        player.arrival_deadline = now + ARRIVAL_TIMEOUT
        if retained:
            player.arrival_scope = self._arrival_scope(player)
            player.retained_transfer = player.arrival_scope is not None
        session.last_move_stamp = None
        session.log('protocol', event='map_change', source=source, dest=dest, cause=reason,
                    epoch=player.view.epoch, position=body.position, yaw=body.yaw,
                    retained_transfer=player.retained_transfer)
        return dict(source=source, destination=dest, waiting_for_position=True)

    async def expire_locked(self, player):
        """A queued pose or load can reach the lock before the next world tick."""
        if not player.arrival_deadline or time.monotonic() < player.arrival_deadline:
            return False
        await self.failed(player, 'arrival_timeout')
        return True

    async def failed(self, player, reason):
        """At most one automatic return. Never start a second trip in a loop."""
        if not player.travel or not player.arrival_deadline:
            return
        if player.actor.body.spaceno != self.home:
            await self.change(player, self.home, reason=reason)
        else:
            # A duplicate failure may still refer to the away scene. One
            # home correction is enough. Only a good sample can make the
            # avatar visible again or permit another outbound trip.
            self.cancel_arrival(player)
            player.return_unconfirmed = True
            body = player.session.char
            async with movement_delivery(player.session):
                await player.session.reply('on_transform_updated', list(body.position), body.yaw)
            player.session.log('protocol', event='map_return_unconfirmed', cause=reason)

    def _arrival_scope(self, player):
        session = player.session
        if not player.lock.locked():
            raise RuntimeError('Character lock required')
        if (not player.space_id or session.state != 'IN_GAME' or session.char is None
                or self.world.players.get(player.actor.guid) is not player
                or session.entity.guid != player.actor.guid
                or self.world.app.space.occupants.get(session.char.id) is not session.char
                or player.actor.body.id != session.char.id):
            return None
        return session.session_id, player.space_id, player.view.epoch

    def defer_until_landed(self, player, key, callback):
        """Keep the first validated server action per key for this transfer only."""
        scope = self._arrival_scope(player)
        if (scope is None or not player.pending or player.arrival_deadline <= time.monotonic()
                or not isinstance(key, str) or not key or not iscoroutinefunction(callback)):
            return False
        token = (*scope, key)
        if token in player.arrival_actions:
            return False
        player.arrival_actions[token] = callback
        return True

    async def run_arrival_actions_locked(self, player):
        """Run once after a validated pose or confirmed retained transfer."""
        if player.pending or not player.arrival_actions:
            return
        scope = self._arrival_scope(player)
        actions, player.arrival_actions = player.arrival_actions, {}
        for token, callback in actions.items():
            if player.pending or scope is None or self._arrival_scope(player) != scope:
                break
            if token[:3] == scope:
                await callback()

    def landed(self, player):
        # A position can reach the command loop before the next timeout tick.
        if player.arrival_actions and player.arrival_deadline <= time.monotonic():
            player.arrival_actions.clear()
        player.arrival_deadline = 0.0
        player.return_unconfirmed = player.retained_transfer = False
        player.arrival_scope = None
        body = player.actor.body
        player.session.log('protocol', event='map_arrival', scene=body.spaceno,
                           position=body.position, yaw=body.yaw, epoch=player.view.epoch)

    async def confirm_arrival_locked(self, player, now):
        body = player.actor.body
        scope = self._arrival_scope(player)
        if scope is None:
            return False
        self.landed(player)
        await self.run_arrival_actions_locked(player)
        if player.pending or player.actor.body is not body or self._arrival_scope(player) != scope:
            return False  # An arrival action started another transfer.
        player.actor.stop_run(now, landing=True)
        if player.pending_finish:
            receipt, tid, number = player.pending_finish
            player.pending_finish = None
            await chapter.notify_locked(self.world, player, receipt, tid, number, chapter.DELETE, client=True)
        return not player.pending and player.actor.body is body and self._arrival_scope(player) == scope

    async def confirm_loading_locked(self, player, now):
        """WorldManager.__all_load_complete:1050 carries no authoritative pose."""
        if (not player.retained_transfer or not player.arrival_scope
                or now >= player.arrival_deadline or player.arrival_scope != self._arrival_scope(player)
                or not await self.confirm_arrival_locked(player, now)):
            return False
        if player.view.collection:
            player.view.collection.observe(player.actor)
        if self.world.app.config.auto_chapter:
            player.view.scene_loaded = True
            await chapter.recover_locked(self.world, player)
        await self.position_triggers_locked(player, now, arriving=True)
        return not player.pending

    async def position_triggers_locked(self, player, now, *, arriving):
        """Sample a checked ground pose under the character lock, once per owner."""
        world = self.world
        if player.pending or world_traps.in_flight(player) or not world.app.config.catalog_items:
            return
        if world.app.config.auto_chapter:
            await chapter.begin_locked(world, player, initial_load=arriving)
            if player.pending:
                return
        await chapter.check_trap_locked(world, player)
        # DungeonFlow owns both initial and dynamic traps. A second scan
        # would close and reopen prompts for event-armed traps on every pose.
        inst = world.dungeons.instance_for_player(player) if world.dungeons else None
        if inst and inst.flow:
            await inst.flow.check_position_locked(world, inst, player, now)
        else:
            for scene, point in await world_traps.step_traps_locked(world, player):
                body = player.actor.body
                if scene == body.spaceno:
                    await world.transform_locked(player, point, body.yaw, source='world_trap')
                    return  # No more objectives at the old position.
        await p9_jianghu_adventure.movement_locked(world, player)
        if player.task_arrival:
            await chapter.resolve_arrival_locked(world, player, now, moved=True)
