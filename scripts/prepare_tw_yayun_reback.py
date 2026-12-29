"""Print TW 63.1.1.79 reback rules from the verified archive (offline only)."""
from hashlib import sha256
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from scripts.inspect_tw_archive import BinTableReader, reader, standard

FIELDS = {
    'yayun_reback_theme_collect': ('theme_id', 'data_index', 'collect_num', 'view', 'reward_stuff'),
    'yayun_reback_view_collect': ('view_id', 'stuff_ids'),
}


def extract():
    index = json.loads(standard.INDEX.with_name('tables_index.json').read_bytes())
    if index['build'] != '63.1.1.79':
        raise ValueError('wrong archive version')
    archive = reader()
    try:
        source = BinTableReader(archive)
        result = {'build': index['build'], 'tables': {}}
        for name, fields in FIELDS.items():
            meta = index['tables'][name]
            table = source.read_table(name)
            rows = [{field: row[field] for field in fields} for key, row in table['rows']
                    if row[fields[0]] == key]
            if (meta['source'] != table['source'] or meta['source_ref'] != table['source_ref']
                    or len(rows) != meta['row_count'] or len({r[fields[0]] for r in rows}) != len(rows)):
                raise ValueError(name)
            result['tables'][name] = dict(source_ref=meta['source_ref'], row_count=len(rows), rows=rows)
        return (json.dumps(result, sort_keys=True, indent=2) + '\n').encode()
    finally:
        archive.close()


if __name__ == '__main__':
    payload = extract()
    print(sha256(payload).hexdigest(), file=sys.stderr)
    sys.stdout.buffer.write(payload)
