import json
from unittest.mock import AsyncMock, Mock

import httpx
import pytest

from neuromorphopy.api import NeuroMorphoClient, search_and_download
from neuromorphopy.exceptions import ApiError


@pytest.fixture
def mock_response():
    resp = Mock()
    resp.raise_for_status = Mock()
    resp.json = Mock(return_value={})
    resp.text = "content"
    return resp


@pytest.fixture
def mock_session(mocker, mock_response):
    # Mock the AsyncClient class to return our mock session
    session = AsyncMock()
    # When session.get() is awaited, it returns mock_response
    session.get.return_value = mock_response

    mocker.patch("httpx.AsyncClient", return_value=session)
    return session


def _page(names: list[str], total: int) -> dict:
    return {
        "_embedded": {
            "neuronResources": [{"neuron_id": int(n[1:]), "neuron_name": n} for n in names]
        },
        "page": {"totalElements": total},
    }


def _search_handler(total: int):
    """Serve `total` fake neurons named n0..n{total-1}, paged by the request's size."""

    def handler(request: httpx.Request) -> httpx.Response:
        page = int(request.url.params["page"])
        size = int(request.url.params["size"])
        names = [f"n{i}" for i in range(page * size, min((page + 1) * size, total))]
        return httpx.Response(200, json=_page(names, total))

    return handler


@pytest.mark.asyncio
async def test_search_sends_filters_as_json_post_body(mock_transport):
    """Space-joined `q` filters made the server honor only the first field."""
    requests = mock_transport(_search_handler(total=1150))
    query = {
        "species": ["rat"],
        "brain_region": ["neocortex"],
        "_sort": {"field": "neuron_name", "order": "desc"},
    }

    async with NeuroMorphoClient() as client:
        neurons = await client.search_neurons(query, show_progress=False)

    assert len(neurons) == 1150
    assert len(requests) == 3
    for request in requests:
        assert request.method == "POST"
        assert request.url.path == "/api/neuron/select"
        assert "q" not in request.url.params
        assert json.loads(request.content) == {"species": ["rat"], "brain_region": ["neocortex"]}
        assert request.url.params["sort"] == "neuron_name,desc"


@pytest.mark.asyncio
async def test_search_without_filters_uses_get(mock_transport):
    requests = mock_transport(_search_handler(total=3))

    async with NeuroMorphoClient() as client:
        neurons = await client.search_neurons({}, show_progress=False)

    assert [n["neuron_name"] for n in neurons] == ["n0", "n1", "n2"]
    assert {(r.method, r.url.path) for r in requests} == {("GET", "/api/neuron")}


@pytest.mark.asyncio
async def test_search_neurons_pagination(mock_transport):
    requests = mock_transport(_search_handler(total=1150))

    async with NeuroMorphoClient() as client:
        neurons = await client.search_neurons({"species": ["mouse"]}, show_progress=False)

    assert len(neurons) == 1150
    assert neurons[0]["neuron_name"] == "n0"
    assert neurons[-1]["neuron_name"] == "n1149"
    assert sorted(int(r.url.params["page"]) for r in requests) == [0, 1, 2]
    assert {r.url.params["size"] for r in requests} == {"500"}


@pytest.mark.asyncio
async def test_search_retries_transient_page_failures(mock_transport):
    """One failed page aborted the whole search."""
    serve = _search_handler(total=1000)
    failures = [
        httpx.Response(503, text="busy"),
        httpx.ConnectTimeout("timed out"),
        httpx.Response(200, text="<html>error page</html>"),
    ]

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.params["page"] == "1" and failures:
            failure = failures.pop(0)
            if isinstance(failure, Exception):
                raise failure
            return failure
        return serve(request)

    requests = mock_transport(handler)

    async with NeuroMorphoClient() as client:
        neurons = await client.search_neurons({"species": ["mouse"]}, show_progress=False)

    assert len(neurons) == 1000
    assert [r.url.params["page"] for r in requests].count("1") == 4


@pytest.mark.asyncio
async def test_search_gives_up_after_max_attempts(mock_transport):
    requests = mock_transport(lambda request: httpx.Response(502, text="bad gateway"))

    async with NeuroMorphoClient() as client:
        with pytest.raises(ApiError, match="after 6 attempts"):
            await client.search_neurons({"species": ["mouse"]}, show_progress=False)

    assert len(requests) == 6


@pytest.mark.asyncio
async def test_search_does_not_retry_client_errors(mock_transport):
    requests = mock_transport(lambda request: httpx.Response(400, text="bad request"))

    async with NeuroMorphoClient() as client:
        with pytest.raises(ApiError) as excinfo:
            await client.search_neurons({"species": ["mouse"]}, show_progress=False)

    assert excinfo.value.status_code == 400
    assert len(requests) == 1


@pytest.mark.asyncio
async def test_search_rejects_short_result(mock_transport):
    def handler(request: httpx.Request) -> httpx.Response:
        page = int(request.url.params["page"])
        names = [f"n{i}" for i in range(page * 500, page * 500 + 400)]  # 100 rows short per page
        return httpx.Response(200, json=_page(names, 1000))

    mock_transport(handler)

    async with NeuroMorphoClient() as client:
        with pytest.raises(ApiError, match="Incomplete search"):
            await client.search_neurons({"species": ["mouse"]}, show_progress=False)


@pytest.mark.asyncio
async def test_search_rejects_duplicate_neuron_ids(mock_transport):
    """An unstable sort can repeat a record on two pages and drop another."""

    def handler(request: httpx.Request) -> httpx.Response:
        page = int(request.url.params["page"])
        names = [f"n{i}" for i in range(page * 500, page * 500 + 500)]
        if page == 0:
            names[0] = "n1"  # n1 twice, n0 never
        return httpx.Response(200, json=_page(names, 1000))

    mock_transport(handler)

    async with NeuroMorphoClient() as client:
        with pytest.raises(ApiError, match="999 unique"):
            await client.search_neurons({"species": ["mouse"]}, show_progress=False)


@pytest.mark.asyncio
async def test_download_neurons_logic(mock_session, mocker, tmp_path):
    # Mock get_swc_url to return a dummy url
    mocker.patch.object(NeuroMorphoClient, "get_swc_url", return_value="http://swc.url")

    # Mock session get for the SWC content
    swc_resp = Mock()
    swc_resp.raise_for_status = Mock()
    swc_resp.text = "SWC CONTENT"
    mock_session.get.return_value = swc_resp

    neurons = [{"neuron_name": "n1"}, {"neuron_name": "n2"}]

    async with NeuroMorphoClient() as client:
        await client.download_neurons(neurons, tmp_path, show_progress=False)

    downloads = tmp_path / "downloads"
    assert (downloads / "n1.swc").exists()
    assert (downloads / "n2.swc").exists()
    assert (downloads / "n1.swc").read_text() == "SWC CONTENT"


def test_search_and_download_raises_when_count_request_fails(mock_transport, tmp_path):
    """A failed count request returned [], so the CLI reported 'Downloaded 0' and exited 0."""
    mock_transport(lambda request: httpx.Response(503, text="Service Unavailable"))

    with pytest.raises(ApiError):
        search_and_download({"species": ["mouse"]}, tmp_path)


@pytest.mark.asyncio
async def test_search_retries_http_429(mock_transport):
    """A rate-limit reply is transient, so the client retries it instead of raising."""
    serve = _search_handler(total=3)
    replies = [httpx.Response(429, text="Too Many Requests")]

    def handler(request: httpx.Request) -> httpx.Response:
        return replies.pop(0) if replies else serve(request)

    requests = mock_transport(handler)

    async with NeuroMorphoClient() as client:
        neurons = await client.search_neurons({"species": ["mouse"]}, show_progress=False)

    assert [n["neuron_name"] for n in neurons] == ["n0", "n1", "n2"]
    assert len(requests) == 2


@pytest.mark.asyncio
async def test_search_rejects_total_that_changes_between_pages(mock_transport):
    """Records added or removed mid-search shift the pages, so the rows can be wrong."""
    serve = _search_handler(total=1000)

    def handler(request: httpx.Request) -> httpx.Response:
        response = serve(request)
        if request.url.params["page"] == "1":
            data = response.json()
            data["page"]["totalElements"] = 1001
            return httpx.Response(200, json=data)
        return response

    mock_transport(handler)

    async with NeuroMorphoClient() as client:
        with pytest.raises(ApiError, match="match count changed from 1000 to 1001"):
            await client.search_neurons({"species": ["mouse"]}, show_progress=False)
