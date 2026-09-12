"""Cryptographic primitives for the SecureDeviceGrid protocol.

Everything except the raw XSalsa20 keystream comes from libsodium via PyNaCl.
The keystream is needed only for the pairing challenge and is implemented in
pure Python below (Salsa20/20 core + HSalsa20 key derivation), verified in tests
against libsodium's secretbox output.
"""

from __future__ import annotations

import hashlib
import secrets
import struct

from nacl import bindings as _b
from nacl.exceptions import CryptoError

KEY_SIZE = 32
NONCE_SIZE = 24
MAC_SIZE = 16


class DecryptError(Exception):
    """Raised when authenticated decryption fails."""


def random_bytes(n: int) -> bytes:
    return secrets.token_bytes(n)


def create_private_key() -> bytes:
    return random_bytes(KEY_SIZE)


def public_key(private_key: bytes) -> bytes:
    return _b.crypto_scalarmult_base(private_key)


def keypair() -> tuple[bytes, bytes]:
    pk, sk = _b.crypto_box_keypair()
    return pk, sk


def box(message: bytes, nonce: bytes, pk: bytes, sk: bytes) -> bytes:
    """crypto_box: returns MAC || ciphertext."""
    return _b.crypto_box(message, nonce, pk, sk)


def box_open(cipher: bytes, nonce: bytes, pk: bytes, sk: bytes) -> bytes:
    try:
        return _b.crypto_box_open(cipher, nonce, pk, sk)
    except CryptoError as exc:
        raise DecryptError(str(exc)) from exc


def beforenm(pk: bytes, sk: bytes) -> bytes:
    return _b.crypto_box_beforenm(pk, sk)


def box_afternm(message: bytes, nonce: bytes, k: bytes) -> bytes:
    return _b.crypto_box_afternm(message, nonce, k)


def box_open_afternm(cipher: bytes, nonce: bytes, k: bytes) -> bytes:
    try:
        return _b.crypto_box_open_afternm(cipher, nonce, k)
    except CryptoError as exc:
        raise DecryptError(str(exc)) from exc


def scalarmult(n: bytes, p: bytes) -> bytes:
    return _b.crypto_scalarmult(n, p)


def scalarmult_base(n: bytes) -> bytes:
    return _b.crypto_scalarmult_base(n)


def sha512(data: bytes) -> bytes:
    return hashlib.sha512(data).digest()


# ---------------------------------------------------------------------------
# Pure-Python Salsa20 / XSalsa20 keystream
# ---------------------------------------------------------------------------
_SIGMA = (0x61707865, 0x3320646E, 0x79622D32, 0x6B206574)
_MASK = 0xFFFFFFFF


def _rotl(v: int, c: int) -> int:
    return ((v << c) | (v >> (32 - c))) & _MASK


def _salsa20_rounds(x: list[int]) -> None:
    for _ in range(10):
        # column round
        x[4] ^= _rotl((x[0] + x[12]) & _MASK, 7)
        x[8] ^= _rotl((x[4] + x[0]) & _MASK, 9)
        x[12] ^= _rotl((x[8] + x[4]) & _MASK, 13)
        x[0] ^= _rotl((x[12] + x[8]) & _MASK, 18)
        x[9] ^= _rotl((x[5] + x[1]) & _MASK, 7)
        x[13] ^= _rotl((x[9] + x[5]) & _MASK, 9)
        x[1] ^= _rotl((x[13] + x[9]) & _MASK, 13)
        x[5] ^= _rotl((x[1] + x[13]) & _MASK, 18)
        x[14] ^= _rotl((x[10] + x[6]) & _MASK, 7)
        x[2] ^= _rotl((x[14] + x[10]) & _MASK, 9)
        x[6] ^= _rotl((x[2] + x[14]) & _MASK, 13)
        x[10] ^= _rotl((x[6] + x[2]) & _MASK, 18)
        x[3] ^= _rotl((x[15] + x[11]) & _MASK, 7)
        x[7] ^= _rotl((x[3] + x[15]) & _MASK, 9)
        x[11] ^= _rotl((x[7] + x[3]) & _MASK, 13)
        x[15] ^= _rotl((x[11] + x[7]) & _MASK, 18)
        # row round
        x[1] ^= _rotl((x[0] + x[3]) & _MASK, 7)
        x[2] ^= _rotl((x[1] + x[0]) & _MASK, 9)
        x[3] ^= _rotl((x[2] + x[1]) & _MASK, 13)
        x[0] ^= _rotl((x[3] + x[2]) & _MASK, 18)
        x[6] ^= _rotl((x[5] + x[4]) & _MASK, 7)
        x[7] ^= _rotl((x[6] + x[5]) & _MASK, 9)
        x[4] ^= _rotl((x[7] + x[6]) & _MASK, 13)
        x[5] ^= _rotl((x[4] + x[7]) & _MASK, 18)
        x[11] ^= _rotl((x[10] + x[9]) & _MASK, 7)
        x[8] ^= _rotl((x[11] + x[10]) & _MASK, 9)
        x[9] ^= _rotl((x[8] + x[11]) & _MASK, 13)
        x[10] ^= _rotl((x[9] + x[8]) & _MASK, 18)
        x[12] ^= _rotl((x[15] + x[14]) & _MASK, 7)
        x[13] ^= _rotl((x[12] + x[15]) & _MASK, 9)
        x[14] ^= _rotl((x[13] + x[12]) & _MASK, 13)
        x[15] ^= _rotl((x[14] + x[13]) & _MASK, 18)


def _salsa20_block(key: bytes, nonce16: bytes) -> bytes:
    """Salsa20/20 core block for a 32-byte key and 16 bytes of (nonce||counter)."""
    k = struct.unpack("<8I", key)
    n = struct.unpack("<4I", nonce16)
    inp = [
        _SIGMA[0],
        k[0],
        k[1],
        k[2],
        k[3],
        _SIGMA[1],
        n[0],
        n[1],
        n[2],
        n[3],
        _SIGMA[2],
        k[4],
        k[5],
        k[6],
        k[7],
        _SIGMA[3],
    ]
    x = list(inp)
    _salsa20_rounds(x)
    return struct.pack("<16I", *[(a + b) & _MASK for a, b in zip(x, inp)])


def hsalsa20(key: bytes, nonce16: bytes) -> bytes:
    k = struct.unpack("<8I", key)
    n = struct.unpack("<4I", nonce16)
    x = [
        _SIGMA[0],
        k[0],
        k[1],
        k[2],
        k[3],
        _SIGMA[1],
        n[0],
        n[1],
        n[2],
        n[3],
        _SIGMA[2],
        k[4],
        k[5],
        k[6],
        k[7],
        _SIGMA[3],
    ]
    _salsa20_rounds(x)
    return struct.pack("<8I", x[0], x[5], x[10], x[15], x[6], x[7], x[8], x[9])


def xsalsa20_xor(message: bytes, nonce: bytes, key: bytes) -> bytes:
    """crypto_stream_xsalsa20_xor equivalent (keystream starts at block 0)."""
    if len(nonce) != NONCE_SIZE or len(key) != KEY_SIZE:
        raise ValueError("bad nonce/key size")
    subkey = hsalsa20(key, nonce[:16])
    out = bytearray()
    counter = 0
    while len(out) < len(message):
        block = _salsa20_block(subkey, nonce[16:] + struct.pack("<Q", counter))
        out += block
        counter += 1
    return bytes(a ^ b for a, b in zip(message, out[: len(message)]))
