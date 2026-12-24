"""Create a separate empty trial realm. No source account or save is imported."""
from dataclasses import replace
import json
import os

from scripts.banquet_trial import identity

MARKER = '.jinling-trial.json'


def configure(cfg):
    marker = cfg.runtime / MARKER
    if not marker.exists():
        return cfg
    if (marker.is_symlink() or not marker.is_file() or not cfg.runtime.name.startswith('catalog-fresh-')
            or json.loads(marker.read_text()) != identity(cfg)):
        raise ValueError('金陵试玩标记与独立空库不匹配')
    return replace(cfg, spaceno=7, jinling_trial=True)


def create():
    from scripts.serve_lab import LAB, lab_config
    cfg, _ = lab_config(LAB, False, catalog_fresh=True)
    cfg.database.parent.mkdir(mode=0o700)
    cfg.database.touch(mode=0o600, exist_ok=False)
    with (cfg.runtime / MARKER).open('x') as stream:
        json.dump(identity(cfg), stream)
    return cfg.runtime.name


if __name__ == '__main__':
    os.umask(0o077)
    print(create())
