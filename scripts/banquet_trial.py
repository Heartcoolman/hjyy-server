"""Explicit 50607 debug copy. No default damage, task edits or original-save mode."""
from dataclasses import dataclass
import json
import os

from hjyy.services import battle_hits, battle_range
from hjyy.services.battle_math import Hit
from hjyy.services.tw_contracts import sync_event
from hjyy.services.visibility import distance

MARKER = '.banquet-debug.json'
# HD skill_cues for model 14659: skill, cue 104 time, animation duration.
# Trial rotation only. No NPC attack stat or order was recovered.
CUES = ((203004, .80739, 2.067), (203005, .43228, 1.567),
        (203006, .70525, 2.834), (203007, .75837, 2.067), (203008, 1.70041, 4.201))


@dataclass(slots=True)
class Fighter:
    position: tuple
    yaw: float
    last: float
    sequence: int = 0
    ready: float = 0
    pending: tuple | None = None


@dataclass(frozen=True)
class Banquet:
    power: int

    def __post_init__(self):
        if type(self.power) is not int or not 0 < self.power < 2**31:
            raise ValueError('需要指定正整数调试攻击力')

    def __call__(self, tw, player, boss, now):
        body, view = boss.body, player.view
        ally = body.story_ally
        if (boss.template != 81022 or not ally or ally.template != 96005
                or not body.point.task_id or body.point.scene != 74
                or view.private_monsters.get((body.point.task_id, 81022)) is not boss):
            return
        if (not view.scene_loaded or player.pending or player.combat.dead
                or ally.guid not in view.members or boss.guid not in view.members
                or body.target != player.actor.entity.wire_id or body.attrs['HP'] <= 1
                or body.resolving or body.returning or body.retired or body.died is not None):
            if isinstance(ally.body, Fighter):
                ally.body.pending = None
                ally.body.last = now
            return
        if not isinstance(ally.body, Fighter):
            ally.body = Fighter(ally.body.position, ally.body.yaw, now)
        state = ally.body
        elapsed, state.last = max(0, now - state.last), now
        if state.pending:
            when, skill, point = state.pending
            if now < when:
                return
            state.pending = None
            if not battle_range.in_area(tw, state.position, state.yaw, point, boss):
                return
            # Local playtest knob, never an inferred TW formula. Player must finish.
            amount = min(body.attrs['HP'] - 1, int(self.power * skill['SKILL_POWER'] * point['damage_pct']))
            body.attrs['HP'] -= amount
            body.publish(boss)
            hit = Hit(amount, False, False, False)
            battle_hits._packed(ally, battle_hits._attack(ally, point),
                                [battle_hits._behit(boss, hit, skill)])
            player.session.log('protocol', event='banquet_debug_hit', skill=skill['id'],
                               damage=amount, remaining=body.attrs['HP'])
            return
        if now < state.ready:
            return
        no, offset, duration = CUES[state.sequence % len(CUES)]
        skill = tw.get('skill', f'{no}_1')
        point = tw.get('hit_points', f'{no}_1_{no}01')
        state.yaw = battle_range.facing(ally, boss, skill)
        if not battle_range.in_reach(tw, ally, boss, skill):
            dest = body.position
            gap = distance(state.position, dest)
            if not gap:
                return
            speed = tw.get('model', 14659)['run_move_speed']
            fraction = min(1, speed * elapsed / gap)
            state.position = tuple(a + (b - a) * fraction for a, b in zip(state.position, dest))
            return
        state.sequence += 1
        state.ready = now + max(duration, skill['common_cd'], skill['cd'])
        state.pending = now + offset, skill, point
        ally.sync(sync_event('ChangePos'), dict(pos=list(state.position), yaw=state.yaw))
        ally.sync(sync_event('ServerSkill'), [state.sequence, no, state.yaw,
                                              [boss.entity.wire_id], [], 0, list(state.position)])


def identity(cfg):
    st = cfg.database.stat()
    if st.st_nlink != 1 or cfg.database.resolve() != cfg.database:
        raise ValueError('调试库不能使用链接')
    return [cfg.runtime.name, st.st_dev, st.st_ino]


def attach(world, cfg):
    marker = cfg.runtime / MARKER
    if not marker.exists():
        return
    if marker.is_symlink() or not marker.is_file():
        raise ValueError('调试标记无效')
    data = json.loads(marker.read_text())
    if data['copy'] != identity(cfg):
        raise ValueError('调试标记与副本不匹配')
    world.banquet_trial = Banquet(data['power'])
    print('寿宴独立调试副本，云永望调试攻击力', data['power'], '玩家补最后一击', flush=True)


def create(source, power):
    from scripts.serve_lab import LAB, lab_config, seed
    trial = Banquet(power)
    cfg, _ = lab_config(LAB, False, catalog_fresh=True)
    seed(source.resolve(strict=True), cfg.database)
    with (cfg.runtime / MARKER).open('x') as f:
        json.dump(dict(copy=identity(cfg), power=trial.power), f)
    return cfg.runtime.name


if __name__ == '__main__':
    import argparse
    from pathlib import Path
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--backup', type=Path, required=True)
    parser.add_argument('--power', type=int, required=True)
    args = parser.parse_args()
    os.umask(0o077)
    print(create(args.backup, args.power))
