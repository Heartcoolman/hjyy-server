"""Count sanitised exception traces and Android dump markers independently.

Supply the local text files in the desired order. Each input yields a separate
summary. A traced exception may be caught, and a dump marker contains no stack.
"""
import argparse
from collections import Counter, defaultdict
from datetime import datetime, timedelta
import json
from pathlib import Path
import re


BURST_MS = 50  # Descriptive spacing only. Keep every marker, including duplicates.
DUMP = re.compile(r'^(\d\d-\d\d \d\d:\d\d:\d\d\.\d{3})\s+Messiah Dump:')
TRACE = re.compile(
    r'^\d{9,12}(?:\.\d+)?\s+([a-zA-Z]+Error|[a-zA-Z]*Exception)\s+'
    r'hexm/(?:\w+/)+\w+\.py:(\w+:\d+)(?:\+\d+)?(?:\s|$)')
FIELD = re.compile(r'(?<!\S)(tasks_data|tasks_finish_map|jingmai_data)=(\S+)')

# Never return arbitrary module paths, symbols, error messages, timestamps or IDs.
SITES = {
    'apply_synced_graph_params:770', 'apply_synced_graph_params:1147',
    'create_my_branch_tasks:1383', 'check_task_finished:1828',
    'notify_move_mode_change:467', 'get_xuewei_level:110',
    'get_npc_pos:314', 'reg_one_npc:81', 'vote_id:31',
}
ERRORS = {'AttributeError', 'TypeError', 'KeyError', 'IndexError', 'NameError', 'ValueError'}
TYPES = {'Tasks', 'FinishTasks', 'JingMaiBag', 'dict', 'list', 'int', 'NoneType'}


def _same_burst(last, stamp):
    if last is None:
        return False
    # Android omits the year. Compare across New Year's midnight, but never
    # merge records just because the clock moved backwards or a file restarted.
    if last.month == 12 and stamp.month == 1:
        stamp = stamp.replace(year=last.year + 1)
    return timedelta(0) <= stamp - last <= timedelta(milliseconds=BURST_MS)


def summarize(lines):
    """Describe trace sites and marker spacing without assigning one to the other."""
    sites, errors = Counter(), Counter()
    fields = defaultdict(set)
    bursts = []
    last = None
    for line in lines:
        marker = DUMP.match(line)
        if marker:
            try:
                stamp = datetime.strptime('2000-' + marker[1], '%Y-%m-%d %H:%M:%S.%f')
            except ValueError:
                continue
            if not _same_burst(last, stamp):
                bursts.append(0)
            bursts[-1] += 1
            last = stamp
            continue
        trace = TRACE.match(line)
        if trace:
            error, site = trace.groups()
            sites[site if site in SITES else 'other'] += 1
            errors[error if error in ERRORS else 'other'] += 1
            for field, kind in FIELD.findall(line, trace.end()):
                fields[field].add(kind if kind in TYPES else 'other')
    return dict(dump_markers=sum(bursts), burst_gap_ms=BURST_MS, burst_sizes=bursts,
                trace_exceptions=sum(sites.values()), trace_sites=dict(sites),
                exception_types=dict(errors),
                observed_fields={k: sorted(v) for k, v in fields.items()})


def main(argv=None):
    parser = argparse.ArgumentParser(description='按输入顺序逐份汇总本地异常轨迹和上报时间记录。')
    parser.add_argument('files', type=Path, nargs='+')
    args = parser.parse_args(argv)
    results = []
    for number, path in enumerate(args.files, 1):
        try:
            # Read only explicit files. A rotated file may overlap its neighbour.
            source = path.with_suffix('') if path.suffix[1:].isdecimal() else path
            if not path.is_file() or source.suffix not in ('.trace', '.txt', '.log'):
                parser.error(f'第 {number} 个输入需要是本地文本日志。')
            with path.open(encoding='utf8', errors='replace') as lines:
                results.append(summarize(lines))
        except OSError:
            parser.error(f'第 {number} 个输入无法读取。')
    print(json.dumps(results, sort_keys=True, indent=2))


if __name__ == '__main__':
    main()
