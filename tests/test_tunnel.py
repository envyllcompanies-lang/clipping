from clipping.core.tunnel import log_says_dead


def test_dead_after_registration():
    assert log_says_dead("Registered tunnel connection ... ERR error=\\"Unauthorized: Tunnel not found\\"")
    assert not log_says_dead("Tunnel not found ... public address: https://x.trycloudflare.com")
    assert not log_says_dead("all good")
