"""Trusted proxy-aware client IP resolution for FastAPI requests."""

from __future__ import annotations

import ipaddress
from collections.abc import Iterable

from fastapi import Request

IPAddress = ipaddress.IPv4Address | ipaddress.IPv6Address
IPNetwork = ipaddress.IPv4Network | ipaddress.IPv6Network


def parse_trusted_proxies(trusted_proxies: Iterable[str]) -> tuple[IPNetwork, ...]:
    """Parse IP/CIDR strings into immutable ipaddress network objects."""
    networks: list[IPNetwork] = []
    for entry in trusted_proxies:
        cleaned = entry.strip()
        if not cleaned:
            continue
        networks.append(ipaddress.ip_network(cleaned, strict=False))
    return tuple(networks)


def _parse_ip(raw: str | None) -> IPAddress | None:
    if not raw:
        return None
    candidate = raw.strip()
    if not candidate:
        return None
    try:
        return ipaddress.ip_address(candidate)
    except ValueError:
        return None


def _is_trusted(addr: IPAddress, trusted_networks: tuple[IPNetwork, ...]) -> bool:
    return any(addr in network for network in trusted_networks)


def resolve_client_ip(
    request: Request,
    trusted_proxies: Iterable[str] = ("127.0.0.1", "::1"),
) -> str:
    """Resolve the client IP address using an explicit trusted-proxy boundary.

    Trust model:
    1. ``request.client.host`` is treated as the authoritative immediate peer.
    2. Forwarded headers (``X-Forwarded-For``, then ``X-Real-IP``) are honored
       **only** when the immediate peer is a valid IP inside ``trusted_proxies``.
    3. For ``X-Forwarded-For``, every comma-separated hop is validated with
       ``ipaddress.ip_address``; if any hop is malformed, the header is rejected
       and the immediate peer IP is returned. Otherwise, hops are walked from
       right to left and the rightmost untrusted hop is returned (preventing
       client-side spoofing of leftmost entries).
    4. Missing ``request.client`` returns ``"unknown"``; non-IP test peers
       (such as Starlette's ``"testclient"``) are returned verbatim without
       trusting forwarded headers.
    """
    if request.client is None or not request.client.host:
        return "unknown"

    peer_host = request.client.host.strip()
    peer_ip = _parse_ip(peer_host)
    if peer_ip is None:
        # e.g. Starlette TestClient's "testclient" — never treated as a trusted proxy
        return peer_host or "unknown"

    trusted_networks = parse_trusted_proxies(trusted_proxies)
    if not _is_trusted(peer_ip, trusted_networks):
        return str(peer_ip)

    xff = request.headers.get("x-forwarded-for")
    if xff is not None:
        raw_hops = [part.strip() for part in xff.split(",")]
        if raw_hops and all(raw_hops):
            parsed_hops: list[IPAddress] = []
            for hop in raw_hops:
                parsed = _parse_ip(hop)
                if parsed is None:
                    return str(peer_ip)
                parsed_hops.append(parsed)

            for hop_ip in reversed(parsed_hops):
                if not _is_trusted(hop_ip, trusted_networks):
                    return str(hop_ip)
            return str(parsed_hops[0])
        return str(peer_ip)

    x_real_ip = _parse_ip(request.headers.get("x-real-ip"))
    if x_real_ip is not None:
        return str(x_real_ip)

    return str(peer_ip)
