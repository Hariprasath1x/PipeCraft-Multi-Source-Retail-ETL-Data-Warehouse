"""Tests for Phase 4G-1 trusted client-IP resolution and API rate limiting."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from backend.app.config import BackendSettings
from backend.app.dependencies import (
    get_platform_repo,
    get_settings_dep,
    get_storage_backend,
)
from backend.app.main import create_app
from backend.app.middleware.client_ip import resolve_client_ip
from backend.app.middleware.rate_limit import (
    SlidingWindowRateLimiter,
    classify_route_group,
)
from backend.app.repositories.platform_repo import InMemoryPlatformRepository
from backend.app.storage.local import LocalStorageBackend


def _make_settings(tmp_path: Path, **overrides: object) -> BackendSettings:
    defaults: dict[str, object] = {
        "jwt_secret_key": "a" * 32,
        "jwt_algorithm": "HS256",
        "jwt_expire_minutes": 60,
        "cors_origins": ("http://localhost:5173",),
        "storage_backend": "local",
        "local_storage_dir": tmp_path / "uploads",
        "max_upload_size_bytes": 1024 * 1024,
        "platform_persistence": "memory",
        "app_env": "development",
        "rate_limit_enabled": True,
        "trusted_proxies": ("127.0.0.1", "::1"),
        "rate_limit_window_seconds": 60,
        "rate_limit_auth_requests": 10,
        "rate_limit_upload_requests": 20,
        "rate_limit_job_requests": 10,
        "rate_limit_read_requests": 120,
        "rate_limit_max_keys": 10000,
    }
    defaults.update(overrides)
    return BackendSettings(**defaults)  # type: ignore[arg-type]


def _make_client(
    tmp_path: Path,
    settings: BackendSettings,
    limiter: SlidingWindowRateLimiter | None = None,
    peer_host: str = "testclient",
) -> tuple[TestClient, InMemoryPlatformRepository]:
    repo = InMemoryPlatformRepository()
    storage = LocalStorageBackend(tmp_path / "uploads")
    app = create_app(settings_override=settings, rate_limiter=limiter)
    app.dependency_overrides[get_settings_dep] = lambda: settings
    app.dependency_overrides[get_platform_repo] = lambda: repo
    app.dependency_overrides[get_storage_backend] = lambda: storage
    return TestClient(app, client=(peer_host, 50000)), repo


def _register_and_get_token(
    client: TestClient, email: str = "user@example.com"
) -> tuple[str, int]:
    res = client.post(
        "/api/v1/auth/register",
        json={
            "email": email,
            "password": "Password123!",
            "full_name": "Rate User",
            "workspace_name": f"{email}-ws",
        },
    )
    assert res.status_code == 201, res.text
    token = res.json()["access_token"]
    proj = client.post(
        "/api/v1/projects",
        headers={"Authorization": f"Bearer {token}"},
        json={"name": "RL Project", "description": "Rate limit test"},
    )
    assert proj.status_code == 201, proj.text
    return token, int(proj.json()["project_id"])


def _fake_request(
    peer_host: str | None,
    headers: dict[str, str] | None = None,
):
    client = SimpleNamespace(host=peer_host) if peer_host is not None else None
    normalized_headers = {
        k.lower(): v for k, v in (headers or {}).items()
    }
    return SimpleNamespace(client=client, headers=normalized_headers)


# ---------------------------------------------------------------------------
# 1. Trusted Client-IP Resolution
# ---------------------------------------------------------------------------


def test_resolve_client_ip_direct_ipv4_and_ipv6() -> None:
    req_v4 = _fake_request("198.51.100.12")
    req_v6 = _fake_request("2001:0db8::0001")
    assert resolve_client_ip(req_v4) == "198.51.100.12"
    assert resolve_client_ip(req_v6) == "2001:db8::1"


def test_resolve_client_ip_ignores_spoofed_xff_from_untrusted_peer() -> None:
    req = _fake_request(
        "198.51.100.77",
        headers={"X-Forwarded-For": "203.0.113.9", "X-Real-IP": "203.0.113.10"},
    )
    assert resolve_client_ip(req, trusted_proxies=("127.0.0.1", "::1")) == "198.51.100.77"


def test_resolve_client_ip_honors_trusted_nginx_peer_ipv4_and_ipv6() -> None:
    req_v4 = _fake_request(
        "127.0.0.1",
        headers={"X-Forwarded-For": "192.0.2.5, 203.0.113.42, 127.0.0.1"},
    )
    assert resolve_client_ip(req_v4, trusted_proxies=("127.0.0.1", "::1")) == "203.0.113.42"

    req_v6 = _fake_request(
        "::1",
        headers={"X-Real-IP": "2001:db8:cafe::17"},
    )
    assert resolve_client_ip(req_v6, trusted_proxies=("127.0.0.1", "::1")) == "2001:db8:cafe::17"


def test_resolve_client_ip_rejects_invalid_forwarded_values() -> None:
    req_bad_xff = _fake_request(
        "127.0.0.1",
        headers={"X-Forwarded-For": "203.0.113.1, not-an-ip"},
    )
    assert resolve_client_ip(req_bad_xff) == "127.0.0.1"

    req_bad_real = _fake_request(
        "127.0.0.1",
        headers={"X-Real-IP": "invalid-host"},
    )
    assert resolve_client_ip(req_bad_real) == "127.0.0.1"


def test_resolve_client_ip_missing_client_info() -> None:
    assert resolve_client_ip(_fake_request(None)) == "unknown"
    assert resolve_client_ip(_fake_request("")) == "unknown"


# ---------------------------------------------------------------------------
# 2. Configuration Validation
# ---------------------------------------------------------------------------


def test_rate_limit_config_validation(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="TRUSTED_PROXIES"):
        _make_settings(tmp_path, trusted_proxies=("not-a-proxy",))
    with pytest.raises(ValueError, match="rate_limit_auth_requests"):
        _make_settings(tmp_path, rate_limit_auth_requests=0)
    with pytest.raises(ValueError, match="rate_limit_max_keys"):
        _make_settings(tmp_path, rate_limit_max_keys=-5)


# ---------------------------------------------------------------------------
# 3. Route-Group Rate Limiting & Headers
# ---------------------------------------------------------------------------


def test_auth_login_and_register_rate_limits_and_retry_after(tmp_path: Path) -> None:
    settings = _make_settings(tmp_path, rate_limit_auth_requests=3)
    client, _ = _make_client(tmp_path, settings)

    # Register uses 1 auth slot
    r1 = client.post(
        "/api/v1/auth/register",
        json={
            "email": "a@example.com",
            "password": "Password123!",
            "full_name": "Alice",
        },
    )
    assert r1.status_code == 201

    # Next 2 logins succeed (slots 2 and 3)
    for _ in range(2):
        r_login = client.post(
            "/api/v1/auth/login",
            json={"email": "a@example.com", "password": "wrong-password"},
        )
        assert r_login.status_code == 401

    # 4th auth request is rate-limited
    r4 = client.post(
        "/api/v1/auth/login",
        json={"email": "a@example.com", "password": "Password123!"},
    )
    assert r4.status_code == 429
    assert int(r4.headers["Retry-After"]) >= 1
    assert r4.json() == {"detail": "Rate limit exceeded. Please retry later."}

    # Registration is also blocked in the same auth bucket
    r5 = client.post(
        "/api/v1/auth/register",
        json={
            "email": "b@example.com",
            "password": "Password123!",
            "full_name": "Bob",
        },
    )
    assert r5.status_code == 429


def test_upload_url_put_and_confirm_rate_limits(tmp_path: Path) -> None:
    settings = _make_settings(
        tmp_path,
        rate_limit_auth_requests=10,
        rate_limit_upload_requests=3,
    )
    client, _ = _make_client(tmp_path, settings)
    token, project_id = _register_and_get_token(client)
    headers = {"Authorization": f"Bearer {token}"}

    csv_bytes = b"customer_id,full_name,email,signup_date\n1,Alice,a@b.com,2026-01-01\n"
    # 1: create upload-url
    u_res = client.post(
        f"/api/v1/projects/{project_id}/datasets/upload-url",
        headers=headers,
        json={
            "dataset_type": "customers",
            "filename": "customers.csv",
            "file_size_bytes": len(csv_bytes),
        },
    )
    assert u_res.status_code == 200
    upload_token = u_res.json()["upload_token"]

    # 2: PUT file
    p_res = client.put(
        f"/api/v1/projects/{project_id}/datasets/upload/{upload_token}",
        headers=headers,
        files={"file": ("customers.csv", csv_bytes, "text/csv")},
    )
    assert p_res.status_code == 200

    # 3: confirm
    c_res = client.post(
        f"/api/v1/projects/{project_id}/datasets/confirm",
        headers=headers,
        json={
            "upload_token": upload_token,
            "original_filename": "customers.csv",
            "dataset_type": "customers",
        },
    )
    assert c_res.status_code == 201, c_res.text

    # 4th upload operation exceeds limit=3
    blocked = client.post(
        f"/api/v1/projects/{project_id}/datasets/upload-url",
        headers=headers,
        json={
            "dataset_type": "orders",
            "filename": "orders.csv",
            "file_size_bytes": 44,
        },
    )
    assert blocked.status_code == 429
    assert int(blocked.headers["Retry-After"]) >= 1


def test_job_submission_and_general_read_limits_and_health_exemption(
    tmp_path: Path,
) -> None:
    settings = _make_settings(
        tmp_path,
        rate_limit_job_requests=2,
        rate_limit_read_requests=4,
    )
    client, _ = _make_client(tmp_path, settings)
    token, project_id = _register_and_get_token(client)
    headers = {"Authorization": f"Bearer {token}"}
    # Note: _register_and_get_token made 1 read-group call (POST /projects)

    # 2 job submissions (both fail validation 400, but still consume job slots)
    for _ in range(2):
        res = client.post(
            f"/api/v1/projects/{project_id}/jobs",
            headers=headers,
            json={"execution_mode": "incremental"},
        )
        assert res.status_code == 400

    res_job_429 = client.post(
        f"/api/v1/projects/{project_id}/jobs",
        headers=headers,
        json={"execution_mode": "incremental"},
    )
    assert res_job_429.status_code == 429

    # POST /projects used the 'write' group, so all 4 'read' slots remain
    for _ in range(4):
        r = client.get(f"/api/v1/projects/{project_id}/jobs", headers=headers)
        assert r.status_code == 200

    r_read_429 = client.get(f"/api/v1/projects/{project_id}/jobs", headers=headers)
    assert r_read_429.status_code == 429

    # Health endpoint remains exempt even after other buckets are exhausted
    for _ in range(10):
        h = client.get("/api/v1/health")
        assert h.status_code == 200


# ---------------------------------------------------------------------------
# 4. Proxy Spoofing vs Trusted Proxy in Full Middleware Flow
# ---------------------------------------------------------------------------


def test_untrusted_spoofed_xff_shares_peer_bucket(tmp_path: Path) -> None:
    settings = _make_settings(
        tmp_path,
        rate_limit_auth_requests=2,
        trusted_proxies=("127.0.0.1",),
    )
    client, _ = _make_client(tmp_path, settings, peer_host="198.51.100.50")

    for fake_ip in ("203.0.113.1", "203.0.113.2"):
        r = client.post(
            "/api/v1/auth/login",
            headers={"X-Forwarded-For": fake_ip},
            json={"email": "nobody@example.com", "password": "Password123!"},
        )
        assert r.status_code == 401

    # Spoofing a third XFF IP still hits the same peer bucket and is blocked
    r3 = client.post(
        "/api/v1/auth/login",
        headers={"X-Forwarded-For": "203.0.113.3"},
        json={"email": "nobody@example.com", "password": "Password123!"},
    )
    assert r3.status_code == 429


def test_trusted_proxy_separates_client_ip_buckets(tmp_path: Path) -> None:
    settings = _make_settings(
        tmp_path,
        rate_limit_auth_requests=1,
        trusted_proxies=("127.0.0.1",),
    )
    client, _ = _make_client(tmp_path, settings, peer_host="127.0.0.1")

    r1 = client.post(
        "/api/v1/auth/login",
        headers={"X-Forwarded-For": "203.0.113.10"},
        json={"email": "nobody@example.com", "password": "Password123!"},
    )
    assert r1.status_code == 401

    # Same client IP is now rate-limited
    r1_blocked = client.post(
        "/api/v1/auth/login",
        headers={"X-Forwarded-For": "203.0.113.10"},
        json={"email": "nobody@example.com", "password": "Password123!"},
    )
    assert r1_blocked.status_code == 429

    # Different client IP via trusted Nginx is allowed
    r2 = client.post(
        "/api/v1/auth/login",
        headers={"X-Forwarded-For": "203.0.113.11"},
        json={"email": "nobody@example.com", "password": "Password123!"},
    )
    assert r2.status_code == 401


# ---------------------------------------------------------------------------
# 5. Disabled Mode, Auth Safety, 3-Second Polling, Window Expiry & Concurrency
# ---------------------------------------------------------------------------


def test_disabled_rate_limiting_preserves_auth_and_authorization(tmp_path: Path) -> None:
    settings = _make_settings(
        tmp_path,
        rate_limit_enabled=False,
        rate_limit_auth_requests=1,
    )
    client, _ = _make_client(tmp_path, settings)

    # More than 1 auth request succeeds when disabled
    token_a, proj_a = _register_and_get_token(client, "alice@example.com")
    token_b, _ = _register_and_get_token(client, "bob@example.com")

    # Authentication & cross-workspace authorization remain enforced
    assert client.get("/api/v1/projects").status_code == 401
    assert (
        client.get(
            f"/api/v1/projects/{proj_a}",
            headers={"Authorization": f"Bearer {token_b}"},
        ).status_code
        == 404
    )
    assert (
        client.get(
            f"/api/v1/projects/{proj_a}",
            headers={"Authorization": f"Bearer {token_a}"},
        ).status_code
        == 200
    )


def test_sliding_window_capacity_preserves_active_buckets_and_prunes_expired() -> None:
    now = [100.0]
    limiter = SlidingWindowRateLimiter(max_keys=2, clock=lambda: now[0])

    # Exhaust active bucket key-1 and partially fill active bucket key-2
    assert limiter.allow("auth", "ip:1.1.1.1", limit=2, window_seconds=60).allowed
    assert limiter.allow("auth", "ip:1.1.1.1", limit=2, window_seconds=60).allowed
    assert limiter.allow("auth", "ip:2.2.2.2", limit=2, window_seconds=60).allowed
    assert limiter.key_count() == 2

    # Capacity is full with active buckets: new key-3 is rejected without eviction
    cap_reject = limiter.allow("auth", "ip:3.3.3.3", limit=2, window_seconds=60)
    assert not cap_reject.allowed
    assert cap_reject.retry_after >= 1
    assert limiter.key_count() == 2

    # Existing exhausted key-1 remains exhausted after capacity pressure
    still_blocked = limiter.allow("auth", "ip:1.1.1.1", limit=2, window_seconds=60)
    assert not still_blocked.allowed

    # Existing non-exhausted key-2 can still use its remaining slot at t=130
    now[0] = 130.0
    assert limiter.allow("auth", "ip:2.2.2.2", limit=2, window_seconds=60).allowed

    # At t=161, key-1 (last seen at t=100) has expired, while key-2 (t=130) is active.
    # Pruning removes key-1 and admits new key-3 without exceeding max_keys=2.
    now[0] = 161.0
    assert limiter.allow("auth", "ip:3.3.3.3", limit=2, window_seconds=60).allowed
    assert limiter.key_count() == 2

    # key-2's t=100 slot expired at t=161 while its t=130 slot remains active:
    # 1 more call is allowed, then key-2 is exhausted until t=191 (t=130 + 60).
    assert limiter.allow("auth", "ip:2.2.2.2", limit=2, window_seconds=60).allowed
    assert not limiter.allow("auth", "ip:2.2.2.2", limit=2, window_seconds=60).allowed
    now[0] = 191.0
    assert limiter.allow("auth", "ip:2.2.2.2", limit=2, window_seconds=60).allowed


def test_route_classification_read_vs_write_methods(tmp_path: Path) -> None:
    settings = _make_settings(
        tmp_path,
        rate_limit_auth_requests=5,
        rate_limit_upload_requests=15,
        rate_limit_job_requests=7,
        rate_limit_read_requests=100,
    )

    assert classify_route_group("GET", "/api/v1/projects/1/jobs", settings) == (
        "read",
        100,
        True,
    )
    assert classify_route_group("HEAD", "/api/v1/projects", settings) == (
        "read",
        100,
        True,
    )

    # Explicit write routes
    assert classify_route_group("POST", "/api/v1/projects", settings) == (
        "write",
        15,
        True,
    )
    assert classify_route_group("DELETE", "/api/v1/projects/42", settings) == (
        "write",
        15,
        True,
    )
    assert classify_route_group(
        "POST", "/api/v1/projects/1/datasets/9/mapping", settings
    ) == ("write", 15, True)

    # Arbitrary/unclassified write methods must NOT fall back to the read group
    for method in ("POST", "PUT", "PATCH", "DELETE"):
        group, limit, prefer_user = classify_route_group(
            method, "/api/v1/projects/1/unknown-action", settings
        ) or ("", 0, False)
        assert group == "write_unclassified"
        assert limit == 7
        assert prefer_user is True


def test_jwt_user_key_isolation_invalid_jwt_fallback_and_cors_on_429(
    tmp_path: Path,
) -> None:
    settings = _make_settings(
        tmp_path,
        rate_limit_auth_requests=10,
        rate_limit_read_requests=2,
        cors_origins=("http://localhost:5173",),
    )
    client, _ = _make_client(tmp_path, settings)
    token_a, proj_a = _register_and_get_token(client, "usera@example.com")
    token_b, proj_b = _register_and_get_token(client, "userb@example.com")

    # Exhaust user A's read quota (2 requests)
    for _ in range(2):
        assert (
            client.get(
                f"/api/v1/projects/{proj_a}",
                headers={"Authorization": f"Bearer {token_a}"},
            ).status_code
            == 200
        )

    blocked_a = client.get(
        f"/api/v1/projects/{proj_a}",
        headers={
            "Authorization": f"Bearer {token_a}",
            "Origin": "http://localhost:5173",
        },
    )
    assert blocked_a.status_code == 429
    assert blocked_a.headers.get("access-control-allow-origin") == "http://localhost:5173"

    # User B from the same client IP has an independent user-keyed read bucket
    ok_b = client.get(
        f"/api/v1/projects/{proj_b}",
        headers={"Authorization": f"Bearer {token_b}"},
    )
    assert ok_b.status_code == 200

    # Invalid JWT falls back to IP key for rate limiting and still returns 401 from auth
    for _ in range(2):
        r = client.get(
            "/api/v1/projects",
            headers={"Authorization": "Bearer not-a-valid-jwt"},
        )
        assert r.status_code == 401
    r_ip_429 = client.get(
        "/api/v1/projects",
        headers={"Authorization": "Bearer another-invalid-jwt"},
    )
    assert r_ip_429.status_code == 429


def test_three_second_job_polling_stays_below_read_threshold(tmp_path: Path) -> None:
    now = [0.0]
    limiter = SlidingWindowRateLimiter(max_keys=100, clock=lambda: now[0])
    settings = _make_settings(tmp_path)  # default read limit = 120 / 60s
    client, _ = _make_client(tmp_path, settings, limiter=limiter)
    token, project_id = _register_and_get_token(client)
    headers = {"Authorization": f"Bearer {token}"}

    # Simulate 20 polls at 3-second intervals across 60 seconds
    for step in range(20):
        now[0] = float(step * 3)
        res = client.get(f"/api/v1/projects/{project_id}/jobs", headers=headers)
        assert res.status_code == 200


def test_concurrent_rate_limiter_thread_safety() -> None:
    limiter = SlidingWindowRateLimiter(max_keys=1000)

    def _hit(_i: int) -> bool:
        return limiter.allow("auth", "ip:203.0.113.99", limit=15, window_seconds=60).allowed

    with ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(_hit, range(40)))

    assert results.count(True) == 15
    assert results.count(False) == 25
