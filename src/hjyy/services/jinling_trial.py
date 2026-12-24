"""New-role defaults for the isolated Jinling playtest, never a settlement."""
from . import chapter, chapter_rules, story_engine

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
