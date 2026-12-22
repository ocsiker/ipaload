"""Anisette server fallback: dead server is skipped, a hanging one triggers a switch."""

import pytest

from ipaload import session as S
from ipaload.gsa import AppleHang


class FakeAni:
    def __init__(self, url):
        self.url = url


def test_fallback(tmp_path, monkeypatch):
    monkeypatch.setenv("IPALOAD_HOME", str(tmp_path))
    monkeypatch.delenv("IPALOAD_ANISETTE", raising=False)
    monkeypatch.setattr(S, "PUBLIC_ANISETTE", ["https://dead", "https://hang", "https://good"])

    def connect(self, url):
        if url in ("https://dead", "local"):
            raise ConnectionError("502")
        self.anisette, self.gs = FakeAni(url), object()

    monkeypatch.setattr(S.Session, "_connect", connect)

    class Acct:
        def __init__(self, gs, ani, email, spd=None):
            self.ani = ani
            self.spd = {"adsid": "A"}

        def login(self, pw, ask):
            if self.ani.url == "https://hang":
                raise AppleHang("hang")

        def app_token(self):
            return {"token": "T", "expiry": 0}

    monkeypatch.setattr(S, "AppleAccount", Acct)
    sess = S.Session("me@example.com", log=lambda m: None)
    assert sess.anisette.url == "https://hang"  # "dead" and "local" fail
    sess.login("pw")
    assert sess.anisette.url == "https://good"
    assert S.load_config()["anisette_last"] == "https://good"
    # next run starts from the server that worked
    assert S.Session("me@example.com", log=lambda m: None).anisette.url == "https://good"


def test_all_hang(tmp_path, monkeypatch):
    monkeypatch.setenv("IPALOAD_HOME", str(tmp_path))
    monkeypatch.setattr(S, "PUBLIC_ANISETTE", ["https://a", "https://b"])
    monkeypatch.setattr(S.Session, "_connect", lambda self, url: setattr(self, "anisette", FakeAni(url)) or setattr(self, "gs", None))

    class Acct:
        def __init__(self, *a, **k):
            pass

        def login(self, pw, ask):
            raise AppleHang("hang")

    monkeypatch.setattr(S, "AppleAccount", Acct)
    with pytest.raises(S.AuthError, match="chờ 30-60"):
        S.Session("me@example.com", log=lambda m: None).login("pw")
