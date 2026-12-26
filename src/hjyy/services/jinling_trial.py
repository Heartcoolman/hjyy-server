"""New-role defaults for the isolated Jinling playtest."""
from . import chapter, chapter_rules, equipment, level_cap, story_engine

LEVEL = 11
START = 6020


def history(tw, school):
    end = chapter_rules.END
    done = set(chapter_rules.route(tw, school)) if school in tw.rows['xinshou_info'] else {end}
    while True:
        options = story_engine.next_candidates(tw, school, done, level=LEVEL)
        if options == [START]:
            return done
        if not options or START in options or options[0] in done:
            raise ValueError('门派任务未能汇合至金陵')
        done.add(options[0])


def initialize(data, tw):
    done = history(tw, data['base']['school'])
    data[chapter.FINISHED] = dict.fromkeys(sorted(done), True)
    chapter._start(data[chapter.TASKS], START)


def _reward_exp(tw, row):
    total = row.get('exp') or 0
    key = row.get('reward_table_no')
    if key:
        reward = tw.rows.get('rewards', {}).get(key)
        if reward and not reward.get('is_random') and (reward.get('exp') or 0) > 0:
            total += reward['exp']
    return total


def starting_level(tw, school, cap=None):
    """Exact level reached after awarding all skipped novice and school tasks."""
    done = history(tw, school)
    tasks = tw.rows.get('tasks', {})
    base = {'school': school, 'level': 1, 'exp': 0}
    for number in sorted(done):
        row = tasks.get(number)
        if row:
            exp = _reward_exp(tw, row)
            if exp > 0:
                level_cap.grant_exp_capped(tw, base, exp, cap)
    return base['level']


def grant_history_rewards(data, world, *, done=None):
    """Grant deterministic rewards of skipped novice + school chapters into bags."""
    tw = world.tw
    tasks = tw.rows.get('tasks', {})
    if done is None:
        done = history(tw, data['base']['school'])
    equipment.initialize(data, tw)
    if getattr(world, 'normal_items', None) is not None:
        world.normal_items.initialize(data)
    if getattr(world, 'task_items', None) is not None:
        world.task_items.initialize(data)
    for number in sorted(done):
        row = tasks.get(number)
        if row:
            chapter_rules.award(data, world, row)
