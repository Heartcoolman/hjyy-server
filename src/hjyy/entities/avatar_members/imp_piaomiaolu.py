"""江湖缥缈录 C2S handlers (TW 63.1.1.79).

Android verified: get_ins and add_ins for stage 100 (docs/wave_android.md).
Other paths remain server-only draft.

Client evidence: service/piaomiaolu/piaomiaolu_service.py, all server calls with
positional arguments only; only piaomiaolu_add_ins has one (ins_idx, :33).
The S2C piaomiaolu_do_event is not registered here. Entering and leaving the four
scenes reuses apply_enter_space/apply_exit_space, which this module does not route.
"""
from hjyy.services import piaomiaolu
from .registry import Method

ROUTES = {
    name: Method(piaomiaolu.request, (arity,), 'catalog')
    for name, arity in (
        ('piaomiaolu_get_ins', 0), ('piaomiaolu_add_ins', 1), ('piaomiaolu_exchange_chip', 0),
        ('piaomiaolu_challenge_boss', 0), ('piaomiaolu_sao_dang', 0),
        ('rpc_piaomiaolu_send_a_key_message', 0))
}
