"""Offline security and decoding tests for fetch_source.py."""
from __future__ import annotations

import socket
from typing import Any

import pytest

from fetch_source import (
    MAX_EDITION_ATTEMPTS,
    FetchSourceError,
    RedirectLimitError,
    UnsafeURLError,
    allowed_domains,
    fetch_edition_variants,
    fetch_url,
)


def public_resolver(host: str, port: int, **_: Any):
    return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", port))]


def private_resolver(host: str, port: int, **_: Any):
    return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("10.0.0.1", port))]


class FakeResponse:
    def __init__(
        self,
        body: bytes = b"ok",
        *,
        code: int = 200,
        url: str = "https://pravo.gov.ru/document/1",
        headers: dict[str, str] | None = None,
    ) -> None:
        self.body = body
        self.code = code
        self.url = url
        self.headers = headers or {}
        self.closed = False

    def getcode(self) -> int:
        return self.code

    def geturl(self) -> str:
        return self.url

    def read(self, amount: int) -> bytes:
        return self.body[:amount]

    def close(self) -> None:
        self.closed = True


def test_private_address_is_rejected_before_network_access() -> None:
    called = False

    def transport(request, timeout):  # noqa: ANN001
        nonlocal called
        called = True
        return FakeResponse()

    with pytest.raises(UnsafeURLError, match="non-public"):
        fetch_url(
            "https://pravo.gov.ru/document/1",
            resolver=private_resolver,
            open_url=transport,
        )
    assert called is False


@pytest.mark.parametrize("address", ["127.0.0.1", "169.254.169.254"])
def test_loopback_and_metadata_addresses_are_rejected(address: str) -> None:
    def resolver(host: str, port: int, **_: Any):
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (address, port))]

    with pytest.raises(UnsafeURLError, match="non-public"):
        fetch_url("https://pravo.gov.ru/document/1", resolver=resolver)


def test_foreign_domain_is_rejected_before_dns_or_network() -> None:
    with pytest.raises(UnsafeURLError, match="not an allowlisted"):
        fetch_url("https://evil.example/law", resolver=public_resolver)


def test_allowlist_can_be_extended_only_by_explicit_environment_setting() -> None:
    domains = allowed_domains({"LEGAL_REVIEW_FETCH_SOURCE_DOMAINS": "law.example.org"})

    def transport(request, timeout):  # noqa: ANN001
        return FakeResponse(b"extended", url=request.full_url)

    result = fetch_url(
        "https://law.example.org/document/1",
        domains=domains,
        resolver=public_resolver,
        open_url=transport,
    )
    assert result.text == "extended"


@pytest.mark.parametrize("url", ["file:///etc/passwd", "javascript:alert(1)"])
def test_non_http_scheme_is_rejected(url: str) -> None:
    with pytest.raises(UnsafeURLError, match="scheme"):
        fetch_url(url, resolver=public_resolver)


def test_cp1251_response_is_decoded_without_charset_header() -> None:
    expected = "Действующая редакция правовой нормы"

    def transport(request, timeout):  # noqa: ANN001
        return FakeResponse(expected.encode("cp1251"), url=request.full_url)

    result = fetch_url(
        "https://pravo.gov.ru/document/1",
        resolver=public_resolver,
        open_url=transport,
    )
    assert result.text == expected
    assert result.encoding == "cp1251"
    assert result.http_code == 200


def test_redirect_ceiling_is_enforced_and_each_target_is_revalidated() -> None:
    opened: list[str] = []

    def transport(request, timeout):  # noqa: ANN001
        opened.append(request.full_url)
        return FakeResponse(
            b"",
            code=302,
            url=request.full_url,
            headers={"Location": f"/redirect/{len(opened)}"},
        )

    with pytest.raises(RedirectLimitError, match="max_redirects=2"):
        fetch_url(
            "https://pravo.gov.ru/start",
            resolver=public_resolver,
            open_url=transport,
            max_redirects=2,
        )
    assert len(opened) == 3


def test_redirect_to_private_address_is_rejected_before_following() -> None:
    opened: list[str] = []

    def mixed_resolver(host: str, port: int, **_: Any):
        address = "127.0.0.1" if host == "docs.pravo.gov.ru" else "93.184.216.34"
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (address, port))]

    def transport(request, timeout):  # noqa: ANN001
        opened.append(request.full_url)
        return FakeResponse(
            b"",
            code=302,
            url=request.full_url,
            headers={"Location": "https://docs.pravo.gov.ru/private"},
        )

    with pytest.raises(UnsafeURLError, match="non-public"):
        fetch_url(
            "https://pravo.gov.ru/start",
            resolver=mixed_resolver,
            open_url=transport,
        )
    assert len(opened) == 1


def test_edition_enumeration_stops_at_configured_attempt_ceiling() -> None:
    opened: list[str] = []

    def transport(request, timeout):  # noqa: ANN001
        opened.append(request.full_url)
        return FakeResponse(b"no matching provision", url=request.full_url)

    results = fetch_edition_variants(
        "https://pravo.gov.ru/proxy/ips/?docbody=&nd=1",
        attempts=3,
        match_text="target disposition",
        delay_seconds=0,
        resolver=public_resolver,
        open_url=transport,
    )
    assert len(results) == 3
    assert len(opened) == 3
    assert ["rdk=0" in opened[0], "rdk=1" in opened[1], "rdk=2" in opened[2]] == [True] * 3


def test_edition_attempts_cannot_exceed_hard_limit() -> None:
    with pytest.raises(FetchSourceError, match="hard maximum"):
        fetch_edition_variants(
            "https://pravo.gov.ru/proxy/ips/?nd=1",
            attempts=MAX_EDITION_ATTEMPTS + 1,
            resolver=public_resolver,
        )
