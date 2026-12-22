"""SRP-6a client exactly as Apple's GrandSlam uses it.

Self-contained so byte-level details match the known-working Rust
implementation (isideload / srp 0.7):
  * RFC 5054 2048-bit group, SHA-256, k = H(N | PAD(g))
  * x = H(salt | H(":" | password))      (no username in x)
  * u = H(PAD(A) | PAD(B))
  * K = H(S)
  * M1 = H(H(N) xor H(PAD(g)) | H(I) | salt | A | B | K)
  * M2 = H(A | M1 | K)
Salt and B are used exactly as received (the generic `srp` package turns the
salt into a bignum, which drops a leading 0x00 byte and breaks login for
roughly 1 in 256 accounts).
"""

from __future__ import annotations

import hashlib
import hmac
import os

N = int(
    "AC6BDB41324A9A9BF166DE5E1389582FAF72B6651987EE07FC3192943DB56050"
    "A37329CBB4A099ED8193E0757767A13DD52312AB4B03310DCD7F48A9DA04FD50"
    "E8083969EDB767B0CF6095179A163AB3661A05FBD5FAAAE82918A9962F0B93B8"
    "55F97993EC975EEAA80D740ADBF4FF747359D041D5C33EA71D281E446B14773B"
    "CA97B43A23FB801676BD207A436C6481F1D2B9078717461A5B9D32E688F87748"
    "544523B524B0D57D5EA77A2775D2ECFA032CFBDBF52FB3786160279004E57AE6"
    "AF874E7303CE53299CCC041C7BC308D82A5698F3A8D0C38271AE35F8E9DBFBB6"
    "94B5C803D89F7AE435DE236D525F54759B65E372FCD68EF20FA7111F9E4AFF73",
    16,
)
G = 2
N_LEN = (N.bit_length() + 7) // 8


def _h(*parts: bytes) -> bytes:
    d = hashlib.sha256()
    for p in parts:
        d.update(p)
    return d.digest()


def _bytes(n: int) -> bytes:
    return n.to_bytes((n.bit_length() + 7) // 8, "big")


def _pad(b: bytes) -> bytes:
    return b.rjust(N_LEN, b"\0")


K_MULT = int.from_bytes(_h(_bytes(N), _pad(_bytes(G))), "big")


class SrpClient:
    def __init__(self, username: bytes, a: bytes | None = None):
        self.username = username
        self.a = int.from_bytes(a or os.urandom(32), "big")
        self.A = _bytes(pow(G, self.a, N))
        self.S: bytes | None = None
        self.K: bytes | None = None
        self.M1: bytes | None = None

    def process(self, password_key: bytes, salt: bytes, B: bytes) -> bytes:
        b_int = int.from_bytes(B, "big")
        if b_int % N == 0:
            raise ValueError("SRP: B không hợp lệ")
        u = int.from_bytes(_h(_pad(self.A), _pad(B)), "big")
        x = int.from_bytes(_h(salt, _h(b":", password_key)), "big")
        base = (b_int - K_MULT * pow(G, x, N)) % N
        self.S = _bytes(pow(base, self.a + u * x, N))
        self.K = _h(self.S)
        hn_xor_hg = bytes(p ^ q for p, q in zip(_h(_bytes(N)), _h(_pad(_bytes(G)))))
        self.M1 = _h(hn_xor_hg, _h(self.username), salt, self.A, B, self.K)
        return self.M1

    def verify_m2(self, m2: bytes) -> bool:
        return hmac.compare_digest(_h(self.A, self.M1, self.K), m2)
