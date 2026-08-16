#!/usr/bin/env python3
"""Safely fetch text from an allowlisted Russian legal source.

Search-result URLs are untrusted input.  This module deliberately uses only
the Python standard library, disables proxy inheritance, validates DNS before
every request (including redirects), and never invokes a shell.
"""
from __future__ import annotations

import argparse
import codecs
import ipaddress
import json
import os
import re
import socket
import sys
import time
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any, Callable, Iterable, Mapping
from urllib.error import HTTPError, URLError
from urllib.parse import parse_qsl, urlencode, urljoin, urlsplit, urlunsplit
from urllib.request import (
    HTTPRedirectHandler,
    ProxyHandler,
    Request,
    build_opener,
)


ALLOWED_SCHEMES = frozenset({"http", "https"})
ALLOWED_LEGAL_DOMAINS = frozenset({
    "arbitr.ru",
    "base.garant.ru",
    "consultant.ru",
    "constitution.ru",
    "docs.cntd.ru",
    "garant.ru",
    "gov.ru",
    "kad.arbitr.ru",
    "ksrf.ru",
    "legalacts.ru",
    "normativ.kontur.ru",
    "pravo.gov.ru",
    "publication.pravo.gov.ru",
    "sudact.ru",
    "sudrf.ru",
    "vsrf.ru",
})
OFFICIAL_IPS_DOMAINS = frozenset({"pravo.gov.ru", "publication.pravo.gov.ru"})
EXTRA_DOMAINS_ENV = "LEGAL_REVIEW_FETCH_SOURCE_DOMAINS"

DEFAULT_MAX_BYTES = 2 * 1024 * 1024
DEFAULT_MAX_REDIRECTS = 5
DEFAULT_MAX_TIME = 15.0
DEFAULT_EDITION_ATTEMPTS = 3
MAX_EDITION_ATTEMPTS = 10
DEFAULT_EDITION_DELAY = 0.5
REDIRECT_CODES = frozenset({301, 302, 303, 307, 308})
USER_AGENT = "LegalReviewSourceFetcher/1.0"

_CHARSET_RE = re.compile(
    br"<meta[^>]+charset\s*=\s*['\"]?\s*([A-Za-z0-9._-]+)",
    re.IGNORECASE,
)
_CONTENT_TYPE_CHARSET_RE = re.compile(r"charset\s*=\s*['\"]?\s*([^;\s'\"]+)", re.I)

Resolver = Callable[..., Iterable[tuple[Any, ...]]]
OpenURL = Callable[[Request, float], Any]


class FetchSourceError(ValueError):
    """Base error for rejected URLs and bounded transport failures."""


class UnsafeURLError(FetchSourceError):
    """The URL, domain, or resolved address is outside the security policy."""


class RedirectLimitError(FetchSourceError):
    """The response exceeded the configured redirect ceiling."""


class ResponseTooLargeError(FetchSourceError):
    """The response exceeded the configured byte ceiling."""


@dataclass(frozen=True)
class FetchResult:
    """Decoded response and auditable transport metadata."""

    text: str
    final_url: str
    http_code: int
    encoding: str
    response_time_ms: int

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


class _NoRedirectHandler(HTTPRedirectHandler):
    """Expose redirects to our validation loop instead of following them."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):  # noqa: ANN001
        return None


def _normalize_domain(value: str) -> str:
    domain = value.strip().casefold().rstrip(".")
    if not domain or "://" in domain or "/" in domain or "@" in domain:
        raise UnsafeURLError(f"invalid allowlist domain: {value!r}")
    try:
        normalized = domain.encode("idna").decode("ascii")
    except UnicodeError as error:
        raise UnsafeURLError(f"invalid allowlist domain: {value!r}") from error
    if not re.fullmatch(r"[a-z0-9.-]+", normalized) or ".." in normalized:
        raise UnsafeURLError(f"invalid allowlist domain: {value!r}")
    return normalized


def allowed_domains(environ: Mapping[str, str] | None = None) -> frozenset[str]:
    """Return the built-in allowlist plus explicitly configured domains."""
    environ = os.environ if environ is None else environ
    raw_extra = environ.get(EXTRA_DOMAINS_ENV, "")
    extras = {
        _normalize_domain(item)
        for item in re.split(r"[,;\s]+", raw_extra)
        if item.strip()
    }
    return frozenset(ALLOWED_LEGAL_DOMAINS | extras)


def _domain_is_allowed(hostname: str, domains: Iterable[str]) -> bool:
    return any(hostname == domain or hostname.endswith("." + domain) for domain in domains)


def _resolved_addresses(
    hostname: str,
    port: int,
    resolver: Resolver,
) -> set[ipaddress.IPv4Address | ipaddress.IPv6Address]:
    try:
        records = resolver(hostname, port, type=socket.SOCK_STREAM)
    except (OSError, socket.gaierror) as error:
        raise UnsafeURLError(f"cannot resolve host {hostname!r}: {error}") from error
    addresses: set[ipaddress.IPv4Address | ipaddress.IPv6Address] = set()
    for record in records:
        try:
            raw_address = record[4][0].split("%", 1)[0]
            addresses.add(ipaddress.ip_address(raw_address))
        except (IndexError, TypeError, ValueError) as error:
            raise UnsafeURLError(f"resolver returned an invalid address for {hostname!r}") from error
    if not addresses:
        raise UnsafeURLError(f"host {hostname!r} resolved to no addresses")
    return addresses


def validate_url(
    url: str,
    *,
    domains: Iterable[str] | None = None,
    resolver: Resolver = socket.getaddrinfo,
) -> str:
    """Validate scheme, allowlisted DNS name, and every resolved IP address."""
    if not isinstance(url, str) or not url.strip():
        raise UnsafeURLError("URL must be a non-empty string")
    raw_url = url.strip()
    try:
        parsed = urlsplit(raw_url)
        port = parsed.port
    except ValueError as error:
        raise UnsafeURLError(f"invalid URL: {raw_url!r}") from error
    scheme = parsed.scheme.casefold()
    if scheme not in ALLOWED_SCHEMES:
        raise UnsafeURLError(f"scheme {parsed.scheme!r} is not allowed")
    if not parsed.netloc or not parsed.hostname:
        raise UnsafeURLError("URL must contain a DNS hostname")
    if parsed.username is not None or parsed.password is not None:
        raise UnsafeURLError("userinfo in source URLs is not allowed")
    hostname = parsed.hostname.casefold().rstrip(".")
    try:
        hostname = hostname.encode("idna").decode("ascii")
    except UnicodeError as error:
        raise UnsafeURLError(f"invalid hostname: {parsed.hostname!r}") from error
    try:
        ipaddress.ip_address(hostname.split("%", 1)[0])
    except ValueError:
        pass
    else:
        raise UnsafeURLError("IP-literal source URLs are not allowed")
    domain_set = frozenset(domains) if domains is not None else allowed_domains()
    if not _domain_is_allowed(hostname, domain_set):
        raise UnsafeURLError(f"host {hostname!r} is not an allowlisted legal source")
    effective_port = port or (443 if scheme == "https" else 80)
    addresses = _resolved_addresses(hostname, effective_port, resolver)
    unsafe = sorted(str(address) for address in addresses if not address.is_global)
    if unsafe:
        raise UnsafeURLError(
            f"host {hostname!r} resolves to non-public address(es): {', '.join(unsafe)}"
        )
    return raw_url


def _default_open_url(request: Request, timeout: float) -> Any:
    opener = build_opener(ProxyHandler({}), _NoRedirectHandler())
    try:
        return opener.open(request, timeout=timeout)
    except HTTPError as error:
        # A disabled redirect handler exposes 3xx responses as HTTPError.
        # Other HTTP status codes still carry a useful response body and code.
        return error


def _header_value(headers: Any, name: str) -> str:
    if headers is None:
        return ""
    value = headers.get(name, "")
    return str(value or "")


def _response_code(response: Any) -> int:
    code = response.getcode() if hasattr(response, "getcode") else getattr(response, "status", 0)
    try:
        return int(code)
    except (TypeError, ValueError) as error:
        raise FetchSourceError(f"response has invalid HTTP status: {code!r}") from error


def _read_bounded(response: Any, max_bytes: int) -> bytes:
    content_length = _header_value(getattr(response, "headers", None), "Content-Length")
    if content_length:
        try:
            advertised = int(content_length)
        except ValueError:
            advertised = -1
        if advertised > max_bytes:
            raise ResponseTooLargeError(
                f"response Content-Length {advertised} exceeds max_bytes={max_bytes}"
            )
    body = response.read(max_bytes + 1)
    if len(body) > max_bytes:
        raise ResponseTooLargeError(f"response exceeds max_bytes={max_bytes}")
    return body


def _known_encoding(name: str | None) -> str | None:
    if not name:
        return None
    candidate = name.strip().strip("'\"")
    try:
        return codecs.lookup(candidate).name
    except LookupError:
        return None


def decode_response(
    body: bytes,
    headers: Any = None,
    *,
    encoding: str | None = None,
) -> tuple[str, str]:
    """Decode a response, falling back to cp1251 for legacy legal portals."""
    candidates: list[str] = []
    if encoding:
        normalized = _known_encoding(encoding)
        if normalized is None:
            raise FetchSourceError(f"unknown requested encoding: {encoding!r}")
        candidates.append(normalized)
    content_type = _header_value(headers, "Content-Type")
    match = _CONTENT_TYPE_CHARSET_RE.search(content_type)
    if match:
        normalized = _known_encoding(match.group(1))
        if normalized:
            candidates.append(normalized)
    if body.startswith(codecs.BOM_UTF8):
        candidates.append("utf-8-sig")
    elif body.startswith((codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE)):
        candidates.append("utf-16")
    meta_match = _CHARSET_RE.search(body[:8192])
    if meta_match:
        normalized = _known_encoding(meta_match.group(1).decode("ascii", errors="ignore"))
        if normalized:
            candidates.append(normalized)
    candidates.extend(("utf-8", "cp1251"))

    seen: set[str] = set()
    for candidate in candidates:
        normalized = _known_encoding(candidate)
        if normalized is None or normalized in seen:
            continue
        seen.add(normalized)
        try:
            return body.decode(normalized), normalized
        except UnicodeDecodeError:
            continue
    return body.decode("cp1251", errors="replace"), "cp1251"


def fetch_url(
    url: str,
    *,
    max_time: float = DEFAULT_MAX_TIME,
    max_bytes: int = DEFAULT_MAX_BYTES,
    max_redirects: int = DEFAULT_MAX_REDIRECTS,
    encoding: str | None = None,
    domains: Iterable[str] | None = None,
    resolver: Resolver = socket.getaddrinfo,
    open_url: OpenURL | None = None,
    clock: Callable[[], float] = time.monotonic,
) -> FetchResult:
    """Fetch one URL under strict SSRF, redirect, size, and timeout limits."""
    if max_time <= 0:
        raise FetchSourceError("max_time must be positive")
    if max_bytes <= 0:
        raise FetchSourceError("max_bytes must be positive")
    if max_redirects < 0:
        raise FetchSourceError("max_redirects must be non-negative")
    domain_set = frozenset(domains) if domains is not None else allowed_domains()
    transport = open_url or _default_open_url
    current_url = url
    started = clock()
    redirects = 0

    while True:
        current_url = validate_url(current_url, domains=domain_set, resolver=resolver)
        elapsed = clock() - started
        remaining = max_time - elapsed
        if remaining <= 0:
            raise FetchSourceError(f"fetch exceeded max_time={max_time}")
        request = Request(
            current_url,
            headers={"User-Agent": USER_AGENT, "Accept": "text/html,text/plain,*/*;q=0.5"},
            method="GET",
        )
        try:
            response = transport(request, remaining)
        except (HTTPError, URLError, OSError, TimeoutError) as error:
            raise FetchSourceError(f"request failed for {current_url}: {error}") from error
        try:
            code = _response_code(response)
            headers = getattr(response, "headers", None)
            if code in REDIRECT_CODES:
                location = _header_value(headers, "Location")
                if not location:
                    raise FetchSourceError(f"HTTP {code} redirect has no Location header")
                if redirects >= max_redirects:
                    raise RedirectLimitError(f"response exceeded max_redirects={max_redirects}")
                redirects += 1
                current_url = urljoin(current_url, location)
                continue

            response_url = response.geturl() if hasattr(response, "geturl") else current_url
            final_url = validate_url(response_url or current_url, domains=domain_set, resolver=resolver)
            body = _read_bounded(response, max_bytes)
            text, detected_encoding = decode_response(body, headers, encoding=encoding)
            elapsed_ms = max(0, round((clock() - started) * 1000))
            return FetchResult(
                text=text,
                final_url=final_url,
                http_code=code,
                encoding=detected_encoding,
                response_time_ms=elapsed_ms,
            )
        finally:
            close = getattr(response, "close", None)
            if callable(close):
                close()


def _with_edition_number(url: str, parameter: str, number: int) -> str:
    parsed = urlsplit(url)
    pairs = [(key, value) for key, value in parse_qsl(parsed.query, keep_blank_values=True) if key != parameter]
    pairs.append((parameter, str(number)))
    return urlunsplit((parsed.scheme, parsed.netloc, parsed.path, urlencode(pairs), parsed.fragment))


def fetch_edition_variants(
    url: str,
    *,
    attempts: int = DEFAULT_EDITION_ATTEMPTS,
    edition_parameter: str = "rdk",
    edition_start: int = 0,
    match_text: str | None = None,
    delay_seconds: float = DEFAULT_EDITION_DELAY,
    sleeper: Callable[[float], None] = time.sleep,
    **fetch_kwargs: Any,
) -> list[FetchResult]:
    """Try a bounded sequence of official-IPS edition numbers.

    The function never performs more than ``attempts`` variants and rejects a
    caller that asks for more than the hard global ceiling.
    """
    if not isinstance(attempts, int) or isinstance(attempts, bool) or attempts <= 0:
        raise FetchSourceError("edition attempts must be a positive integer")
    if attempts > MAX_EDITION_ATTEMPTS:
        raise FetchSourceError(
            f"edition attempts={attempts} exceeds hard maximum {MAX_EDITION_ATTEMPTS}"
        )
    if not re.fullmatch(r"[A-Za-z0-9_.-]+", edition_parameter):
        raise FetchSourceError("edition parameter contains unsupported characters")
    if delay_seconds < 0:
        raise FetchSourceError("edition delay must be non-negative")

    domains = fetch_kwargs.get("domains")
    resolver = fetch_kwargs.get("resolver", socket.getaddrinfo)
    validated = validate_url(url, domains=domains, resolver=resolver)
    hostname = (urlsplit(validated).hostname or "").casefold().rstrip(".")
    if not _domain_is_allowed(hostname, OFFICIAL_IPS_DOMAINS):
        raise UnsafeURLError("edition enumeration is allowed only for the official pravo.gov.ru IPS")

    results: list[FetchResult] = []
    needle = match_text.casefold() if match_text else None
    for offset in range(attempts):
        variant = _with_edition_number(validated, edition_parameter, edition_start + offset)
        result = fetch_url(variant, **fetch_kwargs)
        results.append(result)
        if needle is not None and needle in result.text.casefold():
            break
        if offset + 1 < attempts and delay_seconds:
            sleeper(delay_seconds)
    return results


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Safely fetch an allowlisted legal source URL")
    parser.add_argument("url", help="untrusted search-result URL (http/https only)")
    parser.add_argument("--max-time", type=float, default=DEFAULT_MAX_TIME)
    parser.add_argument("--max-bytes", type=int, default=DEFAULT_MAX_BYTES)
    parser.add_argument("--max-redirects", type=int, default=DEFAULT_MAX_REDIRECTS)
    parser.add_argument("--encoding", help="explicit response encoding; otherwise auto-detect")
    parser.add_argument("--output", help="write decoded response text to this artifact path")
    parser.add_argument("--edition-match", help="enumerate official-IPS editions until text matches")
    parser.add_argument("--edition-param", default="rdk")
    parser.add_argument("--edition-start", type=int, default=0)
    parser.add_argument("--edition-attempts", type=int, default=DEFAULT_EDITION_ATTEMPTS)
    parser.add_argument("--edition-delay", type=float, default=DEFAULT_EDITION_DELAY)
    return parser


def _result_payload(result: FetchResult, output_path: Path | None) -> dict[str, Any]:
    payload = result.to_dict()
    if output_path is not None:
        output_path.parent.mkdir(parents=True, exist_ok=True)
        output_path.write_text(result.text, encoding="utf-8")
        payload["text_path"] = str(output_path)
        payload.pop("text", None)
    return payload


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    fetch_kwargs = {
        "max_time": args.max_time,
        "max_bytes": args.max_bytes,
        "max_redirects": args.max_redirects,
        "encoding": args.encoding,
    }
    try:
        if args.edition_match is not None:
            results = fetch_edition_variants(
                args.url,
                attempts=args.edition_attempts,
                edition_parameter=args.edition_param,
                edition_start=args.edition_start,
                match_text=args.edition_match,
                delay_seconds=args.edition_delay,
                **fetch_kwargs,
            )
            selected = results[-1]
            matched = args.edition_match.casefold() in selected.text.casefold()
            payload = _result_payload(selected, Path(args.output) if args.output else None)
            payload.update({"edition_attempts_used": len(results), "edition_match_found": matched})
        else:
            result = fetch_url(args.url, **fetch_kwargs)
            payload = _result_payload(result, Path(args.output) if args.output else None)
    except (FetchSourceError, OSError, UnicodeError) as error:
        print(f"Fetch source FAILED: {error}", file=sys.stderr)
        return 1
    print(json.dumps(payload, ensure_ascii=False, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
