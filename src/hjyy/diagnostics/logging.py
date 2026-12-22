"""One bounded local log set per server. RPC argument values never enter these files."""
import json
import logging
from logging.handlers import RotatingFileHandler
import time


class Journal:
    FILES = ('server.log', 'protocol.jsonl', 'unknown_rpc.jsonl', 'errors.log', 'sessions.jsonl',
             'gaps.jsonl', 'world.jsonl')

    def __init__(self, directory):
        directory.mkdir(parents=True, exist_ok=True)
        self.handlers = {}
        for name in self.FILES:
            self.handlers[name.split('.')[0]] = RotatingFileHandler(
                directory / name, maxBytes=4 * 1024**2, backupCount=2, encoding='utf8')

    def write(self, stream, **fields):
        line = json.dumps(dict(timestamp=time.time(), **fields), separators=(',', ':'))
        record = logging.LogRecord('hjyy', logging.INFO, '', 0, line, (), None)
        self.handlers[stream].handle(record)

    def close(self):
        for handler in self.handlers.values():
            handler.close()
