"""Wardrobe dye transforms and material costs from TW 63.1.1.79. See docs/tw_dyes.md."""
from collections import Counter
from functools import lru_cache
import math

from .outfits import OutfitError, _require
from .tables import positive
from .task_items import NORMAL_BAG, item_entries


def _body(row, name, body):
    seq = row[name]
    return seq[body if 0 <= body < len(seq) else 0]


def _unit(v):
    return min(1.0, max(0.0, v))


def _matrix(row, body, params):
    """common_color.get_cloth_color_params:301. Ordered RGB rows, four floats each."""
    angle, saturation, brightness = params
    def interpolate(name, value):
        low = _body(row, name + '_min', body)
        return low + (_body(row, name + '_max', body) - low) * value

    s = interpolate('saturation', saturation)
    v = interpolate('intensity', brightness)
    theta = math.radians(angle * 360)
    x = v * s * math.cos(theta)
    y = v * s * math.sin(theta)
    r, g, b = ((c / 255.) ** 2 for c in _body(row, 'overlap_rgb', body))
    a = row.get('intensity_ratio', 2)
    add = [val / 255. * max(0, 1-s) * _unit((brightness-a)/(1-a))
           for val in row.get('add_color', (0, 0, 0))]
    return (
        (r*(.299*v + .701*x + .168*y), g*(.587*v - .587*x + .330*y),
         b*(.114*v - .114*x - .497*y), add[0]),
        (r*(.299*v - .299*x - .328*y), g*(.587*v + .413*x + .035*y),
         b*(.114*v - .114*x + .292*y), add[1]),
        (r*(.299*v - .300*x + 1.25*y), g*(.587*v - .588*x - 1.05*y),
         b*(.114*v + .886*x - .203*y), add[2]),
    )


def _preview(rgb, matrix):
    r, g, b = ((v / 255.) ** 2 for v in rgb)
    return tuple(math.sqrt(_unit(r*x + g*y + b*z + w)) for x, y, z, w in matrix)


def _band(row, suffix, sat, val):
    matches = []
    for key, value in (('s_', sat), ('v_', val)):
        if key + suffix in row:
            index = -1
            for i, (lo, hi) in enumerate(row[key + suffix]):
                if lo <= value < hi:
                    index = i
            if index < 0:
                return
            matches.append(index)
    if matches:
        return row['rgb_' + suffix][min(matches)]


@lru_cache(maxsize=256)
def _color(palette, body, params, matrix):
    row = dict(palette)
    # White and black bands count all 256 hue samples at the chosen S/V.
    rgb = _body(row, 'initial_rgb', body)
    counts = Counter()
    if any(row.get(k) for k in ('s_w', 's_b', 'v_w', 'v_b')):
        for i in range(256):
            c = _preview(rgb, _matrix(row, body, (i/255., *params[1:])))
            val = max(c)
            sat = 1 - min(c) / val if val else 0
            for suffix in ('w', 'b'):
                band = _band(row, suffix, sat, val)
                if band is not None:
                    counts[band] += 1
    if counts:
        return max(counts, key=counts.get)
    return tuple(int(255 * v) for v in _preview(rgb, matrix))


def cost(row, body, rgb):
    radius = row.get(f'radius_{body}', ())
    for i, ref in enumerate(row.get(f'valuable_{body}', ())):
        d = sum(w*(a-b)**2 for w, a, b in zip((2, 4, 3), ref, rgb, strict=True))
        if d <= radius[i] ** 2:
            return row['valuable_id'][i], row['valuable_num'][i]
    return row['base_id'], row['base_num']


def _source(tw, no):
    row = tw.rows['cloth_color'].get(no)
    _require(row and row.get('base_id') and row.get('base_num') and not row.get('special_hair')
             and not row.get('translucent_effect') and no in tw.rows['part_info'],
             'unsupported_color')
    return row


def _params(values):
    _require(type(values) is list and len(values) == 3
             and all(type(v) in (float, int) and 0 <= v <= 1 for v in values), 'invalid_color')
    return tuple(float(v) for v in values)


def render(tw, base, no, values):
    rows, body, school = tw.rows, base['body_type'], base['school']
    params = _params(values)
    row = _source(tw, no)
    part = rows['part_info'][no]
    meshes = (part.get(f'meshes_{body}_{school}') or part.get(f'meshes_{body}')
              or part.get('meshes') or ())
    _require(meshes and len(meshes) < 12 and all(isinstance(v, str) and v for v in meshes),
             'invalid_mesh')
    matrix = _matrix(row, body, params)
    color = _color(tuple(row.items()), body, params, matrix)
    transforms = [matrix]
    if no in rows['cloth2_color']:
        transforms.append(_matrix(rows['cloth2_color'][no], body, params))
        if no in rows['cloth3_color']:
            transforms.append(_matrix(rows['cloth3_color'][no], body, params))
    return meshes, tuple(v for mat in transforms for line in mat for v in line), color


def projection(tw, base, no, plan):
    if not plan:
        return {}
    values = plan['dyeing_plans'][plan['used_dyeing_plan']]
    if not values:
        return {}
    meshes, transform, color = render(tw, base, no, values)
    return dict(dyeing_param=dict(meshes=list(meshes), transform=list(transform)),
                dyeing_color=list(color))


def validate(tw, state):
    equip = state['equip_views']
    plans = equip.get('dyeing', {})
    for no, plan in plans.items():
        _require(no in equip['has_views'], 'locked')
        _source(tw, no)
        slots = plan['dyeing_plans']
        _require(1 <= len(slots) <= 3 and 0 <= plan['used_dyeing_plan'] < len(slots)
                 and len(plan['dyeing_plan_cost']) == len(slots)
                 and plan['adjust_end_time'] == [0]*len(slots), 'invalid_plan')
        for values, amount in zip(slots, plan['dyeing_plan_cost'], strict=True):
            if not values:
                _require(amount == 0, 'invalid_plan_cost')
                continue
            color = render(tw, state['base'], no, values)[2]
            _require(cost(tw.get('cloth_color', no), state['base']['body_type'], color)[1]
                     == amount, 'invalid_plan_cost')


def refresh(tw, state):
    """Regenerate public transforms only from the selected owner's plan."""
    equip = state['equip_views']
    from . import b3_collect_look
    validate(tw, state)
    for no, entry in equip['dress_views'].items():
        plan = equip.get('dyeing', {}).get(no)
        equip['dress_views'][no] = dict(index=entry['index'],
                                        **projection(tw, state['base'], no, plan),
                                        **b3_collect_look.public_view(equip, no))


def _consume(bag, number, amount):
    _require(positive(amount) and positive(number), 'invalid_material')
    stacks = [(key, item) for key, item in item_entries(bag) if item['No'] == number]
    _require(sum(v['wrap_count'] for _, v in stacks) >= amount, 'not_enough_dye')
    for key, item in sorted(stacks, key=lambda pair: pair[1]['index']):
        used = min(amount, item['wrap_count'])
        item['wrap_count'] -= used
        if not item['wrap_count']:
            del bag[key]
        amount -= used
        if not amount:
            break


def apply(tw, state, name, args):
    equip, base = state['equip_views'], state['base']
    no, idx = args[:2]
    _require(positive(no) and no in equip['has_views'], 'locked')
    _require(type(idx) is int and idx >= 0, 'invalid_plan')
    row = _source(tw, no)
    plan = equip.get('dyeing', {}).get(no, dict(dyeing_plans=[[]], used_dyeing_plan=0,
                                                dyeing_plan_cost=[0], adjust_end_time=[0]))
    slots = plan['dyeing_plans']
    if name == 'rpc_unlock_dyeing_plan':
        _require(idx == len(slots), 'invalid_plan')
        fee = tw.rows['cloth_color_plan_cost'].get(idx+1)
        _require(fee and fee.get('currency_no') in (2, 3), 'unsupported_currency')
        currency = {2: 'silver', 3: 'gold'}[fee['currency_no']]
        _require(base.get(currency, 0) >= fee['price'], 'insufficient_balance')
        base[currency] -= fee['price']
        slots.append([])
        plan['dyeing_plan_cost'].append(0)
        plan['adjust_end_time'].append(0)
        event = 7
    elif name == 'rpc_use_dyeing_plan':
        _require(idx < len(slots), 'invalid_plan')
        plan['used_dyeing_plan'] = idx
        event = 8
    else:
        _require(idx < len(slots), 'invalid_plan')
        params = list(_params(args[2]))
        _require(slots[idx] != params, 'unchanged')
        rgb = render(tw, base, no, params)[2]
        number, amount = cost(row, base['body_type'], rgb)
        _consume(state[NORMAL_BAG], number, amount)
        slots[idx] = params
        plan['dyeing_plan_cost'][idx] = amount
        plan['used_dyeing_plan'] = idx
        event = 9
    equip.setdefault('dyeing', {})[no] = plan
    refresh(tw, state)
    return dict(event=event, errcode=0, data=dict(view_no=no))
