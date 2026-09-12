import os

from nacl import bindings as b

from pydevismart import crypto, protobuf


def test_xsalsa20_matches_libsodium_secretbox():
    # secretbox ciphertext (after the 16-byte MAC) == message XOR keystream[32:]
    for size in (1, 32, 64, 100, 200):
        key = os.urandom(32)
        nonce = os.urandom(24)
        msg = os.urandom(size)
        ct = b.crypto_secretbox(msg, nonce, key)[16:]
        stream = crypto.xsalsa20_xor(bytes(32 + size), nonce, key)
        expected = bytes(m ^ s for m, s in zip(msg, stream[32:]))
        assert ct == expected


def test_hsalsa20_known_vector():
    # From the NaCl paper / libsodium tests: hsalsa20 with the "shared" key and zero-ish nonce
    shared = bytes(
        [
            0x4A,
            0x5D,
            0x9D,
            0x5B,
            0xA4,
            0xCE,
            0x2D,
            0xE1,
            0x72,
            0x8E,
            0x3B,
            0xF4,
            0x80,
            0x35,
            0x0F,
            0x25,
            0xE0,
            0x7E,
            0x21,
            0xC9,
            0x47,
            0xD1,
            0x9E,
            0x33,
            0x76,
            0xF0,
            0x9B,
            0x3C,
            0x1E,
            0x16,
            0x17,
            0x42,
        ]
    )
    firstkey = crypto.hsalsa20(shared, bytes(16))
    assert (
        firstkey.hex()
        == "1b27556473e985d462cd51197a9a46c76009549eac6474f206c4ee0844f68389"
    )


def test_protobuf_roundtrip():
    payload = protobuf.encode(
        [
            (1, "varint", 7),
            (2, "string", "abc"),
            (3, "fixed32", 0xF09D8CA8),
            (4, "bytes", b"\x00\x01"),
            (5, "varint", 300),
        ]
    )
    f = protobuf.decode(payload)
    assert protobuf.get(f, 1) == 7
    assert protobuf.get_str(f, 2) == "abc"
    assert protobuf.get(f, 3) == 0xF09D8CA8
    assert protobuf.get(f, 4) == b"\x00\x01"
    assert protobuf.get(f, 5) == 300


def test_box_roundtrip_and_prefix_layout():
    pk, sk = crypto.keypair()
    pk2, sk2 = crypto.keypair()
    n = os.urandom(24)
    c = crypto.box(b"hello", n, pk2, sk)
    assert len(c) == 5 + 16
    assert crypto.box_open(c, n, pk, sk2) == b"hello"
    k = crypto.beforenm(pk2, sk)
    k2 = crypto.beforenm(pk, sk2)
    assert k == k2
    assert crypto.box_open_afternm(crypto.box_afternm(b"x", n, k), n, k2) == b"x"
