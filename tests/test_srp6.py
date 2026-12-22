"""SRP client vs. an independent server-side computation (RFC 5054 / Apple GSA)."""

import hashlib
import os

from ipaload.srp6 import G, K_MULT, N, SrpClient, _bytes, _pad


def H(*p):
    return hashlib.sha256(b"".join(p)).digest()


def server(username, pw_key, salt, A):
    x = int.from_bytes(H(salt, H(b":", pw_key)), "big")
    v = pow(G, x, N)
    b = int.from_bytes(os.urandom(32), "big")
    B = _bytes((K_MULT * v + pow(G, b, N)) % N)
    u = int.from_bytes(H(_pad(A), _pad(B)), "big")
    S = _bytes(pow(int.from_bytes(A, "big") * pow(v, u, N), b, N))
    K = H(S)
    hx = bytes(p ^ q for p, q in zip(H(_bytes(N)), H(_pad(_bytes(G)))))
    M1 = H(hx, H(username), salt, A, B, K)
    return B, M1, H(A, M1, K), S


def test_srp_many_including_leading_zero_salt():
    for i in range(200):
        user = b"someone@gmail.com"
        pw = os.urandom(32)
        salt = (b"\x00" if i % 2 else b"") + os.urandom(15)
        c = SrpClient(user)
        B, m1, m2, S = server(user, pw, salt, c.A)
        assert c.process(pw, salt, B) == m1
        assert c.verify_m2(m2)
        assert c.S == S
        assert not SrpClient(user, c.a.to_bytes(32, "big")).process(b"wrong" * 6, salt, B) == m1
