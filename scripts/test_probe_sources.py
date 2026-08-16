"""Offline tests for the legal-source canary probe."""

from __future__ import annotations

from urllib.error import URLError

from probe_sources import (
    DOMAINS,
    FetchResponse,
    classify_response,
    probe_sources,
    run,
)


def _response(body: str, *, status: int = 200, elapsed: float = 0.12) -> FetchResponse:
    return FetchResponse(
        status_code=status,
        body=body.encode("utf-8"),
        content_type="text/html; charset=utf-8",
        elapsed_seconds=elapsed,
        final_url="https://example.test/",
    )


def test_meaningful_html_is_ok() -> None:
    body = "<html><body><main>" + ("Текст правового документа. " * 20) + "</main></body></html>"
    assert classify_response(_response(body)) == "ok"


def test_empty_javascript_shell_is_detected() -> None:
    body = '<!doctype html><html><body><div id="root"></div><script src="app.js"></script></body></html>'
    assert classify_response(_response(body)) == "shell-without-content"


def test_block_page_is_not_treated_as_content() -> None:
    body = "<html><body><h1>Access denied</h1>" + ("request blocked " * 30) + "</body></html>"
    assert classify_response(_response(body)) == "blocked"


def test_probe_sources_uses_injected_fetcher_and_preserves_order() -> None:
    called: list[str] = []

    def fake_fetcher(domain: str, timeout: float) -> FetchResponse:
        called.append(domain)
        assert timeout == 1.5
        return _response("<html><body>" + (domain + " content ") * 30 + "</body></html>")

    selected = DOMAINS[:3]
    results = probe_sources(selected, timeout=1.5, workers=1, fetcher=fake_fetcher)

    assert called == list(selected)
    assert [result.domain for result in results] == list(selected)
    assert [result.status for result in results] == ["ok", "ok", "ok"]


def test_offline_mode_does_not_call_fetcher(capsys) -> None:
    def forbidden_fetcher(domain: str, timeout: float) -> FetchResponse:
        raise AssertionError(f"network fetch attempted for {domain} with {timeout}")

    assert run(["--offline"], fetcher=forbidden_fetcher) == 0
    output = capsys.readouterr().out
    assert "Офлайн-режим" in output
    assert "offline-skipped" in output
    assert all(domain in output for domain in DOMAINS)


def test_total_network_failure_is_reported_without_exception(capsys) -> None:
    def failing_fetcher(domain: str, timeout: float) -> FetchResponse:
        raise URLError("offline test")

    assert run(["--workers", "1"], fetcher=failing_fetcher) == 0
    output = capsys.readouterr().out
    assert "Сеть недоступна для всех источников" in output
    assert output.count("network-error") == len(DOMAINS)
