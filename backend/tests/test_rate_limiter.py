from types import SimpleNamespace

from app.security.rate_limiter import RateLimiter


def _request(x_forwarded_for: str | None, peer: str = "192.0.2.10"):
    headers = {"x-forwarded-for": x_forwarded_for} if x_forwarded_for else {}
    return SimpleNamespace(headers=headers, client=SimpleNamespace(host=peer))


def test_uses_address_before_trusted_proxy():
    limiter = RateLimiter(app=lambda scope, receive, send: None, trusted_proxy_hops=1)

    assert limiter._get_client_ip(_request("198.51.100.7, 35.191.0.1")) == "198.51.100.7"


def test_ignores_attacker_prepended_forwarded_address():
    limiter = RateLimiter(app=lambda scope, receive, send: None, trusted_proxy_hops=1)

    assert (
        limiter._get_client_ip(
            _request("203.0.113.99, 198.51.100.7, 35.191.0.1")
        )
        == "198.51.100.7"
    )


def test_falls_back_to_peer_without_complete_trusted_chain():
    limiter = RateLimiter(app=lambda scope, receive, send: None, trusted_proxy_hops=1)

    assert limiter._get_client_ip(_request("203.0.113.99")) == "192.0.2.10"