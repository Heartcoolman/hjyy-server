"""Run from a checkout with 'uv run --locked start.py'."""
from pathlib import Path
import sys

if __name__ == '__main__':
    if sys.version_info < (3, 14):
        sys.exit('请使用 Python 3.14，或在项目目录运行 uv run --locked start.py')
    sys.dont_write_bytecode = True
    sys.path.insert(0, str(Path(__file__).resolve().parent / 'src'))
    try:
        from hjyy.__main__ import cli
    except ModuleNotFoundError as exc:
        sys.exit(f'缺少模块 {exc.name}。请在项目目录运行 uv run --locked start.py。')
    cli()
