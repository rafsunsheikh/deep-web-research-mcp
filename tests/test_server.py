from __future__ import annotations

import sys
from pathlib import Path

import pytest
from mcp import ClientSession
from mcp.client.stdio import StdioServerParameters, stdio_client

from server import DeepResearchService, ScrapedDocument, SearxSearchResult, UnsafeURLError, tokenize

ROOT = Path(__file__).resolve().parent.parent


def test_tokenize_normalizes_text() -> None:
    assert tokenize("Solid-state batteries, 2026 edition!") == [
        "solid",
        "state",
        "batteries",
        "2026",
        "edition",
    ]


def test_rank_documents_sorts_highest_relevance_first() -> None:
    service = DeepResearchService(score_threshold=0.0)
    documents = [
        ScrapedDocument(
            url="https://example.com/1",
            title="Battery breakthroughs",
            clean_content="Solid-state batteries improved energy density in recent prototypes.",
            metadata={},
            tokens=tokenize("Battery breakthroughs Solid-state batteries improved energy density in recent prototypes."),
        ),
        ScrapedDocument(
            url="https://example.com/2",
            title="Unrelated gardening guide",
            clean_content="Tomatoes and soil care tips for spring.",
            metadata={},
            tokens=tokenize("Unrelated gardening guide Tomatoes and soil care tips for spring."),
        ),
    ]

    ranked = service.rank_documents("recent breakthroughs in solid-state batteries", documents)

    assert ranked[0].url == "https://example.com/1"
    assert ranked[0].rank_score >= ranked[1].rank_score


def test_postprocess_preserves_paragraphs_and_filters_live_page_noise() -> None:
    text = """
    Latest Updates
    10 hrs ago
    Trump says US will obliterate Iran's power plants if the strait stays closed.

    This live page is now closed.

    Iranian officials said energy sites linked to the US could be targeted in response.
    """

    cleaned = DeepResearchService._postprocess_extracted_text(  # noqa: SLF001
        text,
        url="https://example.com/news/live/abc",
        title="Live updates",
    )

    assert "Latest Updates" not in cleaned
    assert "10 hrs ago" not in cleaned
    assert "This live page is now closed." not in cleaned
    assert "Trump says US will obliterate" in cleaned
    assert "\n\n" in cleaned


@pytest.mark.asyncio
async def test_scrape_single_document_uses_html_extraction() -> None:
    service = DeepResearchService(score_threshold=0.0)

    class FakeResponse:
        def __init__(self, text: str) -> None:
            self.text = text

        def raise_for_status(self) -> None:
            return None

    async def fake_resolve(host: str, port):  # noqa: ANN001
        return ["93.184.215.14"]

    service._resolve_host = fake_resolve  # type: ignore[method-assign]  # noqa: SLF001

    class FakeClient:
        async def request(self, method: str, url: str, params=None, follow_redirects=True):  # noqa: ANN001
            if url.endswith("/robots.txt"):
                return FakeResponse("User-agent: *\nAllow: /\n")
            return FakeResponse(
                """
                <html>
                  <head>
                    <title>Example Article</title>
                    <meta name="description" content="Useful article">
                    <link rel="canonical" href="https://example.com/article">
                  </head>
                  <body>
                    <main>
                      <p>Solid-state batteries are moving from lab demos to pilot manufacturing.</p>
                    </main>
                    <a href="/related">Related</a>
                  </body>
                </html>
                """
            )

    from server import SearxSearchResult

    document = await service._scrape_single_document(  # noqa: SLF001
        client=FakeClient(),  # type: ignore[arg-type]
        result=SearxSearchResult(url="https://example.com/article", title="Fallback title", snippet="snippet"),
        ctx=None,
    )

    assert document is not None
    assert document.title == "Example Article"
    assert "Solid-state batteries" in document.clean_content
    assert document.metadata["canonical_url"] == "https://example.com/article"
    assert "https://example.com/related" in document.metadata["backlinks"]


@pytest.mark.asyncio
async def test_mcp_tool_is_discoverable_over_stdio() -> None:
    server_params = StdioServerParameters(
        command=sys.executable,
        args=[str(ROOT / "server.py")],
        cwd=str(ROOT),
    )

    async with stdio_client(server_params) as streams:
        read_stream, write_stream = streams
        session = ClientSession(read_stream, write_stream)
        async with session:
            await session.initialize()
            tools = await session.list_tools()

    tool_names = {tool.name for tool in tools.tools}
    assert "deep_web_research" in tool_names


@pytest.mark.asyncio
async def test_deep_research_end_to_end_with_mocks(monkeypatch: pytest.MonkeyPatch) -> None:
    service = DeepResearchService(score_threshold=0.0)

    async def fake_search(*args, **kwargs):  # noqa: ANN002, ANN003
        from server import SearxSearchResult

        return [
            SearxSearchResult(
                url="https://example.com/article",
                title="Example Article",
                snippet="solid-state battery progress",
                metadata={"engine": "fake"},
            )
        ]

    async def fake_scrape(*args, **kwargs):  # noqa: ANN002, ANN003
        return [
            ScrapedDocument(
                url="https://example.com/article",
                title="Example Article",
                clean_content="Solid-state battery progress is accelerating in pilot lines.",
                metadata={"engine": "fake"},
                tokens=tokenize("Example Article Solid-state battery progress is accelerating in pilot lines."),
            )
        ]

    async def fake_ensure_ready(*args, **kwargs):  # noqa: ANN002, ANN003
        return None

    # Without this the test would really start a SearXNG Docker container.
    monkeypatch.setattr(service, "ensure_searxng_ready", fake_ensure_ready)
    monkeypatch.setattr(service, "search_searxng", fake_search)
    monkeypatch.setattr(service, "scrape_documents", fake_scrape)

    response = await service.deep_research("solid-state battery progress")

    assert response.query == "solid-state battery progress"
    assert len(response.results) == 1
    assert response.results[0].url == "https://example.com/article"


@pytest.mark.asyncio
async def test_ensure_searxng_ready_starts_and_schedules_shutdown(monkeypatch: pytest.MonkeyPatch) -> None:
    service = DeepResearchService(
        searxng_idle_timeout_seconds=600,
        searxng_startup_timeout_seconds=1,
    )
    calls: list[str] = []
    readiness = iter([False, True])

    async def fake_ready() -> bool:
        calls.append("ready")
        return next(readiness)

    def fake_start() -> bool:
        calls.append("start")
        return True

    async def fake_wait() -> None:
        calls.append("wait")

    class DummyTask:
        def __init__(self) -> None:
            self._done = False

        def cancel(self) -> None:
            calls.append("cancel")
            self._done = True

        def done(self) -> bool:
            return self._done

    monkeypatch.setattr(service, "_searxng_endpoint_ready", fake_ready)
    monkeypatch.setattr(service, "_start_searxng_runtime", fake_start)
    monkeypatch.setattr(service, "_wait_for_searxng_ready", fake_wait)
    monkeypatch.setattr(
        "server.asyncio.create_task",
        lambda coro: (coro.close(), DummyTask())[1],
    )

    await service.ensure_searxng_ready()

    assert calls[:3] == ["ready", "start", "wait"]
    assert service._owns_searxng_runtime is True  # noqa: SLF001


@pytest.mark.asyncio
async def test_ensure_searxng_ready_reschedules_existing_shutdown(monkeypatch: pytest.MonkeyPatch) -> None:
    service = DeepResearchService()
    service._owns_searxng_runtime = True  # noqa: SLF001
    calls: list[str] = []

    class OldTask:
        def __init__(self) -> None:
            self._done = False

        def cancel(self) -> None:
            calls.append("cancel-old")
            self._done = True

        def done(self) -> bool:
            return self._done

    class NewTask:
        def done(self) -> bool:
            return False

        def cancel(self) -> None:
            calls.append("cancel-new")

    service._searxng_stop_task = OldTask()  # noqa: SLF001

    async def fake_ready() -> bool:
        calls.append("ready")
        return True

    monkeypatch.setattr(service, "_searxng_endpoint_ready", fake_ready)
    monkeypatch.setattr("server.asyncio.create_task", lambda coro: (coro.close(), NewTask())[1])

    await service.ensure_searxng_ready()

    assert calls == ["cancel-old", "ready"]
    assert isinstance(service._searxng_stop_task, NewTask)  # noqa: SLF001


class _Response:
    def __init__(self, text: str = "", status_code: int = 200, location: str | None = None) -> None:
        self.text = text
        self.status_code = status_code
        self.headers = {"location": location} if location else {}
        self.is_redirect = location is not None

    def raise_for_status(self) -> None:
        return None


def _service_with_fake_dns(table: dict[str, list[str]]) -> DeepResearchService:
    service = DeepResearchService(score_threshold=0.0, rate_limit_seconds=0, allow_private_urls=False)

    async def fake_resolve(host: str, port):  # noqa: ANN001
        return table[host]

    service._resolve_host = fake_resolve  # type: ignore[method-assign]  # noqa: SLF001
    return service


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("url", "reason"),
    [
        ("file:///etc/passwd", "scheme 'file' is not allowed"),
        ("ftp://example.org/x", "scheme 'ftp' is not allowed"),
        ("http://localhost:8888/search", "host 'localhost' is a local address"),
        ("http://127.0.0.1/", "non-public address 127.0.0.1"),
        ("http://169.254.169.254/latest/meta-data/", "non-public address 169.254.169.254"),
        ("http://192.168.1.1/admin", "non-public address 192.168.1.1"),
        ("http://[::1]:8080/", "non-public address ::1"),
        ("http://[::ffff:10.0.0.1]/", "non-public address ::ffff:10.0.0.1"),
        ("http://intranet.test/", "non-public address 10.1.2.3"),
    ],
)
async def test_ensure_url_is_public_refuses_local_and_private_targets(url: str, reason: str) -> None:
    service = _service_with_fake_dns({"intranet.test": ["10.1.2.3"]})

    with pytest.raises(UnsafeURLError) as excinfo:
        await service.ensure_url_is_public(url)

    assert reason in str(excinfo.value)


@pytest.mark.asyncio
async def test_ensure_url_is_public_accepts_public_host() -> None:
    service = _service_with_fake_dns({"example.com": ["93.184.215.14"]})

    await service.ensure_url_is_public("https://example.com/article")


@pytest.mark.asyncio
async def test_allow_private_urls_opt_in_still_refuses_file_scheme() -> None:
    service = DeepResearchService(allow_private_urls=True)

    await service.ensure_url_is_public("http://192.168.1.1/admin")
    with pytest.raises(UnsafeURLError) as excinfo:
        await service.ensure_url_is_public("file:///etc/passwd")
    assert "scheme 'file' is not allowed" in str(excinfo.value)


@pytest.mark.asyncio
async def test_scrape_skips_public_page_that_redirects_to_metadata_endpoint(monkeypatch: pytest.MonkeyPatch) -> None:
    service = _service_with_fake_dns({"example.com": ["93.184.215.14"]})
    requested: list[str] = []

    class RedirectingClient:
        async def request(self, method: str, url: str, params=None, follow_redirects=True):  # noqa: ANN001
            requested.append(url)
            assert follow_redirects is False, "page fetches must follow redirects by hand"
            if url.endswith("/robots.txt"):
                return _Response("User-agent: *\nAllow: /\n")
            return _Response(status_code=302, location="http://169.254.169.254/latest/meta-data/")

    def fail_fallback(*args, **kwargs):  # noqa: ANN002, ANN003
        raise AssertionError("the trafilatura fallback must not run for a blocked redirect")

    monkeypatch.setattr("server.trafilatura.fetch_url", fail_fallback)

    document = await service._scrape_single_document(  # noqa: SLF001
        client=RedirectingClient(),  # type: ignore[arg-type]
        result=SearxSearchResult(url="https://example.com/article"),
        ctx=None,
    )

    assert document is None
    assert not any("169.254.169.254" in url for url in requested)


@pytest.mark.asyncio
async def test_scrape_never_requests_private_search_result() -> None:
    service = _service_with_fake_dns({})
    requested: list[str] = []

    class RecordingClient:
        async def request(self, method: str, url: str, params=None, follow_redirects=True):  # noqa: ANN001
            requested.append(url)
            return _Response("<html></html>")

    document = await service._scrape_single_document(  # noqa: SLF001
        client=RecordingClient(),  # type: ignore[arg-type]
        result=SearxSearchResult(url="http://127.0.0.1:8888/search?q=x"),
        ctx=None,
    )

    assert document is None
    assert requested == []


@pytest.mark.asyncio
@pytest.mark.parametrize("max_results", [0, -1, 21])
async def test_deep_research_rejects_out_of_range_max_results(max_results: int) -> None:
    service = DeepResearchService()

    with pytest.raises(ValueError) as excinfo:
        await service.deep_research("anything", max_results=max_results)

    assert "max_results must be between 1 and 20" in str(excinfo.value)
