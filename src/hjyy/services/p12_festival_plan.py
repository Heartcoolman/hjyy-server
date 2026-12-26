"""Validated local GM schedules. No changes to the client clock or static data.

SERVER_DRAFT_POLICY: explicit non-overlapping half-open windows. The archive
does not prescribe a GM rotation, shared stock or a dynamic cap override.
Optional administrator limits refer only to SKUs of the selected modes.
"""
from dataclasses import dataclass
import json
import re

from .p12_festival_catalog import InvalidPlan
from .tables import positive

_INSTANCE = re.compile(r'[A-Za-z0-9][A-Za-z0-9._-]{0,63}')
_LIMIT = (1 << 63) - 1


def identity(instance, revision):
    if (type(instance) is not str or not _INSTANCE.fullmatch(instance)
            or not positive(revision) or revision > _LIMIT):
        raise InvalidPlan('实例名限 64 位字母、数字、点、横线和下划线，修订号须为正整数')


def _quotas(raw, allowed):
    if type(raw) is not dict:
        raise InvalidPlan('限购配置应按商品编号提供')
    items = {}
    for key, cap in raw.items():
        if type(key) is str and key.isascii() and key.isdecimal() and len(key) <= 10:
            key = int(key)
        if (not positive(key) or key not in allowed or key in items
                or type(cap) is not int or not 0 <= cap <= _LIMIT):
            raise InvalidPlan('限购仅适用于本次商品，数量须为非负整数')
        items[key] = cap
    return items


@dataclass(frozen=True, slots=True)
class Window:
    festival_id: int
    modes: tuple
    start_ts: int
    end_ts: int
    exchange_until: int
    npc_batch: int | None
    server_limits: dict
    dynamic_limits: dict
    shops: dict
    exchange_shops: frozenset
    claims: frozenset

    @classmethod
    def parse(cls, catalog, data):
        if type(data) is not dict or data.keys() - {
            'festival_id', 'modes', 'start_ts', 'end_ts', 'exchange_until', 'npc_batch',
            'server_limits', 'dynamic_limits'
        }:
            raise InvalidPlan('节日时段字段不完整或含未知字段')
        festival = data.get('festival_id')
        modes = data.get('modes')
        catalog.validate(festival, modes)
        start, end = data.get('start_ts'), data.get('end_ts')
        until = data.get('exchange_until', end)
        if (not all(type(t) is int for t in (start, end, until))
                or not 0 <= start < end <= until < 253402300800):
            raise InvalidPlan('开始必须早于结束，兑换截止不能早于结束')
        batch = data.get('npc_batch')
        if batch is not None and (not positive(batch) or batch not in catalog.spawns):
            raise InvalidPlan('NPC 刷新批次不存在')
        offers, eligible, swaps = {}, set(), set()
        # Any wire discriminator must resolve to exactly one current mode.
        claims = {('festival', festival)}
        for mode in modes:
            claims.add(('mode', mode))
            details = catalog.mode_info[mode]
            if details.components == ('plugin',):
                claims.update(('rpc', n) for n in catalog.plugins[mode].rpcs)
                continue
            for shop in catalog.shop_modes.get(mode, ()):
                row = catalog.shops.get(shop, {})
                idx = row.get('data_index', shop)
                if 'EXCHANGE' in row.get('jump_args', ''):
                    swaps.add(shop)
                offers[shop] = idx
                eligible.update(catalog.sale_index[idx]['stuffs'])
                claims.add(('shop', shop))
            for part, mapping in (('loop', catalog.loops), ('token', catalog.tokens),
                                  ('rebate', catalog.rebates), ('exchange', catalog.exchanges)):
                for entry in mapping.get(mode, ()):
                    claims.add((part, entry))
            for kind in ('commit', 'lottery'):
                if kind in details.components:
                    if (kind, 0) in claims:
                        raise InvalidPlan('同一时段不能启用多个无活动编号的同类请求')
                    claims.add((kind, 0))
        return cls(festival, tuple(sorted(modes)), start, end, until, batch,
                   _quotas(data.get('server_limits', {}), eligible),
                   _quotas(data.get('dynamic_limits', {}), eligible),
                   offers, frozenset(swaps), frozenset(claims))

    def phase(self, now):
        if now < self.start_ts:
            return 'not_started'
        if now < self.end_ts:
            return 'running'
        if now < self.exchange_until:
            return 'exchange_only'
        return 'ended'

    def document(self):
        return {k: getattr(self, k) for k in (
            'festival_id', 'modes', 'start_ts', 'end_ts', 'exchange_until',
            'npc_batch', 'server_limits', 'dynamic_limits')}

    def public(self, catalog, now):
        phase = self.phase(now)
        modes = list(self.modes)
        shops = set(self.shops)
        if phase == 'exchange_only':
            shops = self.exchange_shops
            modes = [m for m in modes if (catalog.exchanges.get(m)
                     or catalog.tokens.get(m) or catalog.circles.get(m)
                     or catalog.shop_modes.get(m, set()) & shops)]
        return dict(start_ts=self.start_ts, end_ts=self.end_ts, exchange_until=self.exchange_until,
                    phase=phase, active_modes=modes, shops=sorted(shops))


def rotation(catalog, slots):
    if type(slots) not in (tuple, list) or not slots:
        raise InvalidPlan('轮播计划至少需要一个时段')
    windows = tuple(sorted((Window.parse(catalog, data) for data in slots), key=lambda w: w.start_ts))
    if any(a.exchange_until > b.start_ts for a, b in zip(windows, windows[1:])):
        raise InvalidPlan('同一轮播的时段不能重叠，含兑换宽限期')
    return json.dumps([w.document() for w in windows], sort_keys=True, separators=(',', ':'))


def decode(catalog, publications):
    plans, windows = {}, []
    for key, pub in publications.items():
        if pub.action == 'stop':
            plans[key] = ()
            continue
        plan = tuple(Window.parse(catalog, d) for d in json.loads(pub.plan))
        for slot in plan:
            for other in windows:
                if (slot.start_ts < other.exchange_until and other.start_ts < slot.exchange_until
                        and slot.claims & other.claims):
                    raise InvalidPlan('同一时段的节日入口、商店或子活动与其他实例冲突')
            windows.append(slot)
        plans[key] = plan
    return plans
