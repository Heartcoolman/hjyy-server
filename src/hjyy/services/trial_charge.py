"""Local Jinling trial only. No billing API or credentials. See docs/jinling_charge.md."""
from time import time as clock
from uuid import uuid4

from hjyy.services.day_play import owner
from hjyy.services.movement import movement_delivery
from hjyy.sync.schema import View


def _pack(tw, pid):
    if type(pid) is not bytes or not pid.isascii() or len(pid) > 64:
        return None
    key = pid.decode('ascii')
    row = tw.rows.get('charges', {}).get(key)
    if (not row or row['type'] != 0 or row['id'] != key or row.get('money_type')
            or row['gold'] <= 0 or row.get('first_give') != row.get('normal_give')
            or row.get('normal_give', -1) < 0):
        return None
    return row


async def purchase(session, pid):
    app = session.app
    row = _pack(app.world.tw, pid) if app.config.jinling_trial else None
    if row is None:
        # A successful privateparam event would launch the billing SDK.
        await session.reply('rpc_charge', 'privateparam', 259180, {})
        return

    rules = app.world.tw.get('charges_const', 1)
    credit = row['gold'] + row['normal_give']
    async with owner(session, 'base', 'rpc_get_privateparam') as player:
        if player is None:
            return
        props = player.actor.properties
        now = int(clock())
        if (props.has_root('trial_charge_ts')
                and now - props.snapshot_root('trial_charge_ts', View.STORE) < rules['charge_interval']):
            await session.reply('rpc_charge', 'charge', rules['multiple_click_tips'], {})
            return
        total = props.snapshot_root('base', View.STORE).get('diamond', 0) + credit
        if total >= 2**31:
            await session.reply('rpc_charge', 'charge', 259180, {})
            return

        def save(state):
            state['trial_charge_ts'] = now
            state['base']['diamond'] = total
            return b'trial_charge'

        receipt = await app.world.change_locked(player, uuid4().hex, save)
        async with movement_delivery(session):
            await app.world.flush_owner(player)
            await session.reply('rpc_charge', 'charge', 0, dict(product_id=pid))
        await app.db.delivered(receipt)
        session.log('protocol', event='trial_yuanbao', amount=row['gold'],
                    bonus=row['normal_give'], credit=credit)
