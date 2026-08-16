#!/usr/bin/env python3
"""Canary probe for public Russian legal sources.

The probe is diagnostic: it prints reachability and content-shell status, but does
not make the legal-review workflow depend on any single provider.
"""

from __future__ import annotations

import argparse
import html
import re
import socket
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from typing import Callable, Iterable, Sequence
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen


DOMAINS = (
    "pravo.gov.ru",
    "publication.pravo.gov.ru",
    "docs.cntd.ru",
    "normativ.kontur.ru",
    "base.garant.ru",
    "consultant.ru",
    "vsrf.ru",
    "sudact.ru",
    "kad.arbitr.ru",
)

MAX_BODY_BYTES = 256 * 1024
MIN_VISIBLE_TEXT = 180
USER_AGENT = "legal-review-source-probe/1.0"

_NON_CONTENT_RE = re.compile(
    r"<(?:script|style|noscript|svg)\b[^>]*>.*?</(?:script|style|noscript|svg)\s*>",
    re.IGNORECASE | re.DOTALL,
)
_COMMENT_RE = re.compile(r"<!--.*?-->", re.DOTALL)
_TAG_RE = re.compile(r"<[^>]+>")
_SPACE_RE = re.compile(r"\s+")

_BLOCK_MARKERS = (
    "access denied",
    "доступ ограничен",
    "captcha",
    "cloudflare ray id",
    "проверка браузера",
    "robot check",
)
_SHELL_MARKERS = (
    'id="root"></div>',
    "id='root'></div>",
    'id="app"></div>',
    "id='app'></div>",
    "enable javascript to run this app",
    "для работы сайта необходимо включить javascript",
)


@dataclass(frozen=True)
class FetchResponse:
    """Small transport-neutral response used by the classifier and offline tests."""

    status_code: int
    body: bytes
    content_type: str
    elapsed_seconds: float
    final_url: str


@dataclass(frozen=True)
class ProbeResult:
    domain: str
    status: str
    elapsed_seconds: float


Fetcher = Callable[[str, float], FetchResponse]


def fetch_url(domain: str, timeout: float) -> FetchResponse:
    """Fetch one domain. Tests replace this function and never touch the network."""

    url = f"https://{domain}/"
    request = Request(
        url,
        headers={
            "User-Agent": USER_AGENT,
            "Accept": "text/html,application/xhtml+xml,application/pdf;q=0.8,*/*;q=0.5",
        },
    )
    started = time.perf_counter()
    try:
        with urlopen(request, timeout=timeout) as response:  # noqa: S310 - fixed HTTPS domains
            body = response.read(MAX_BODY_BYTES + 1)[:MAX_BODY_BYTES]
            content_type = response.headers.get("Content-Type", "")
            return FetchResponse(
                status_code=response.getcode(),
                body=body,
                content_type=content_type,
                elapsed_seconds=time.perf_counter() - started,
                final_url=response.geturl(),
            )
    except HTTPError as error:
        body = error.read(MAX_BODY_BYTES + 1)[:MAX_BODY_BYTES]
        return FetchResponse(
            status_code=error.code,
            body=body,
            content_type=error.headers.get("Content-Type", "") if error.headers else "",
            elapsed_seconds=time.perf_counter() - started,
            final_url=error.geturl(),
        )


def _decode_body(body: bytes, content_type: str) -> str:
    charset_match = re.search(r"charset\s*=\s*[\"']?([\w.-]+)", content_type, re.I)
    encodings = [charset_match.group(1)] if charset_match else []
    encodings.extend(["utf-8", "cp1251"])
    for encoding in encodings:
        try:
            return body.decode(encoding)
        except (LookupError, UnicodeDecodeError):
            continue
    return body.decode("utf-8", errors="replace")


def visible_text(document: str) -> str:
    """Extract enough visible text to distinguish content from an empty JS shell."""

    without_comments = _COMMENT_RE.sub(" ", document)
    without_non_content = _NON_CONTENT_RE.sub(" ", without_comments)
    without_tags = _TAG_RE.sub(" ", without_non_content)
    return _SPACE_RE.sub(" ", html.unescape(without_tags)).strip()


def classify_response(response: FetchResponse) -> str:
    """Return a compact status suitable for the command-line table."""

    if response.status_code >= 400:
        return f"http-{response.status_code}"
    if not response.body.strip():
        return "empty"

    document = _decode_body(response.body, response.content_type)
    lowered = document.casefold()
    if any(marker in lowered for marker in _BLOCK_MARKERS):
        return "blocked"

    content_type = response.content_type.casefold()
    looks_like_html = "html" in content_type or "<html" in lowered or "<!doctype" in lowered
    if looks_like_html:
        text = visible_text(document)
        shell_marker = any(marker in lowered for marker in _SHELL_MARKERS)
        if len(text) < MIN_VISIBLE_TEXT or (shell_marker and len(text) < MIN_VISIBLE_TEXT * 3):
            return "shell-without-content"
    elif len(response.body) < MIN_VISIBLE_TEXT:
        return "empty"

    return "ok"


def probe_domain(domain: str, timeout: float, fetcher: Fetcher = fetch_url) -> ProbeResult:
    started = time.perf_counter()
    try:
        response = fetcher(domain, timeout)
    except (URLError, TimeoutError, socket.timeout, OSError) as error:
        reason = getattr(error, "reason", error)
        label = str(reason).strip().replace("\n", " ") or error.__class__.__name__
        return ProbeResult(domain, f"network-error: {label}", time.perf_counter() - started)
    except Exception as error:  # The canary must report transport failures without a traceback.
        label = str(error).strip().replace("\n", " ") or error.__class__.__name__
        return ProbeResult(domain, f"probe-error: {label}", time.perf_counter() - started)
    return ProbeResult(domain, classify_response(response), response.elapsed_seconds)


def probe_sources(
    domains: Iterable[str] = DOMAINS,
    *,
    timeout: float,
    workers: int,
    fetcher: Fetcher = fetch_url,
) -> list[ProbeResult]:
    """Probe domains in parallel while preserving their configured table order."""

    domain_list = list(domains)
    if not domain_list:
        return []

    def run(domain: str) -> ProbeResult:
        return probe_domain(domain, timeout, fetcher)

    with ThreadPoolExecutor(max_workers=min(workers, len(domain_list))) as executor:
        return list(executor.map(run, domain_list))


def print_table(results: Sequence[ProbeResult]) -> None:
    headers = ("Домен", "Статус", "Время ответа")
    rows = [
        (result.domain, result.status, f"{result.elapsed_seconds:.2f} с")
        for result in results
    ]
    widths = [
        max(len(headers[index]), *(len(row[index]) for row in rows)) if rows else len(headers[index])
        for index in range(3)
    ]
    print(" | ".join(headers[index].ljust(widths[index]) for index in range(3)))
    print("-+-".join("-" * width for width in widths))
    for row in rows:
        print(" | ".join(row[index].ljust(widths[index]) for index in range(3)))


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description=(
            "Проверить доступность правовых источников и отличить содержательную страницу "
            "от пустой HTML/JavaScript-оболочки."
        )
    )
    parser.add_argument(
        "--timeout",
        type=float,
        default=8.0,
        help="сетевой timeout одного HTTP-запроса в секундах (default: 8)",
    )
    parser.add_argument(
        "--workers",
        type=int,
        default=6,
        help="число одновременных проверок (default: 6)",
    )
    parser.add_argument(
        "--offline",
        action="store_true",
        help="не обращаться к сети; проверить безопасное офлайн-завершение",
    )
    return parser


def run(argv: list[str] | None = None, *, fetcher: Fetcher = fetch_url) -> int:
    args = build_parser().parse_args(argv)
    if args.timeout <= 0:
        build_parser().error("--timeout должен быть положительным")
    if args.workers <= 0:
        build_parser().error("--workers должен быть положительным")

    if args.offline:
        results = [ProbeResult(domain, "offline-skipped", 0.0) for domain in DOMAINS]
        print_table(results)
        print("\nОфлайн-режим: сеть не запрашивалась; доступность источников не оценивалась.")
        return 0

    results = probe_sources(
        timeout=args.timeout,
        workers=args.workers,
        fetcher=fetcher,
    )
    print_table(results)
    network_failures = [result for result in results if result.status.startswith("network-error")]
    if len(network_failures) == len(results):
        print(
            "\nСеть недоступна для всех источников. Это провал сетевого предусловия, "
            "а не проверка качества промпта."
        )
    elif any(result.status != "ok" for result in results):
        print("\nЧасть источников недоступна или вернула оболочку; см. статусы в таблице.")
    else:
        print("\nВсе источники ответили содержательными страницами.")
    return 0


def main() -> int:
    return run()


if __name__ == "__main__":
    raise SystemExit(main())
