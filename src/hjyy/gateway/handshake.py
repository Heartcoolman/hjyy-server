"""Legacy interop with our own ephemeral or locally generated key only."""
import asyncio
import os
from pathlib import Path
import secrets

from cryptography.hazmat.primitives import hashes, serialization as ser
from cryptography.hazmat.primitives.asymmetric import padding, rsa
from generated import client_gate_pb2 as gate, common_pb2 as pb
from hjyy.protocol.entity_id import validate_client_id
from hjyy.protocol.methods import GATE_CLIENT, GATE_SERVICE, parse


def make_key():
    return rsa.generate_private_key(public_exponent=65537, key_size=2048)


def local_pair(directory: Path):
    directory.mkdir(parents=True, exist_ok=True, mode=0o700)
    private = directory / 'private.pem'
    public = directory / 'public.pem'
    if private.exists():
        key = ser.load_pem_private_key(private.read_bytes(), password=None)
        if not isinstance(key, rsa.RSAPrivateKey) or key.key_size != 2048:
            raise ValueError('Expected local RSA-2048 key')
    else:
        key = make_key()
        encoded = key.private_bytes(ser.Encoding.PEM, ser.PrivateFormat.PKCS8, ser.NoEncryption())
        with os.fdopen(os.open(private, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), 'wb') as fp:
            fp.write(encoded)
    pem = key.public_key().public_bytes(ser.Encoding.PEM, ser.PublicFormat.SubjectPublicKeyInfo)
    if not public.exists():
        with public.open('xb') as fp:
            fp.write(pem)
    elif public.read_bytes() != pem:
        raise ValueError('Local key pair mismatch')
    return key


def _session_key(key, encrypted, seed):
    if len(encrypted) != 256:
        raise ValueError('Expected RSA-2048 block')
    data = key.decrypt(encrypted, padding.OAEP(padding.MGF1(hashes.SHA1()), hashes.SHA1(), None))
    session = parse(gate.SessionKey, data)
    if session.seed != seed or len(session.session_key) != 20:
        raise ValueError('Invalid session data')
    if not all(2 <= len(p) <= 9 for p in (session.random_padding_header, session.random_padding_tail)):
        raise ValueError('Invalid padding length')
    return session.session_key


async def handshake(session):
    conn = session.conn

    async def receive(name, message):
        method, payload = await conn.read_frame()
        if method != GATE_SERVICE[name]:
            raise ValueError('Invalid handshake sequence')
        return parse(message, payload)

    await receive('seed_request', pb.Void)
    seed = secrets.randbits(63)
    await conn.send(GATE_CLIENT['seed_reply'], gate.SessionSeed(seed=seed).SerializeToString())
    session.transition('WAIT_SESSION_KEY')
    envelope = await receive('session_key', gate.EncryptString)
    key = await asyncio.to_thread(_session_key, session.app.key, envelope.encryptstr, seed)
    conn.enable_encryption(key)
    await conn.send(GATE_CLIENT['session_key_ok'], b'')
    session.transition('WAIT_CONNECT')
    req = await receive('connect_server', pb.ConnectServerRequest)
    conn.enable_compression()
    if req.type != req.NEW_CONNECTION:
        reply = pb.ConnectServerReply(type=pb.ConnectServerReply.RECONNECT_FAILED)
        await conn.send(GATE_CLIENT['connect_reply'], reply.SerializeToString())
        raise ValueError('Reconnect unsupported')
    validate_client_id(req.clientid)
    session.client_id = req.clientid
    reply = pb.ConnectServerReply(type=pb.ConnectServerReply.CONNECTED)
    await conn.send(GATE_CLIENT['connect_reply'], reply.SerializeToString())
    session.transition('ACCOUNT_READY')
