import logging
import socket

import httpx
import pytest


@pytest.fixture
def sample_query_dict():
    return {
        "filters": {
            "species": ["mouse", "rat"],
            "brain_region": ["neocortex"],
        },
        "sort": {"field": "brain_region", "ascending": False},
    }


@pytest.fixture
def sample_swc_content():
    return """# n T x y z R P
1 1 0.0 0.0 0.0 1.0 -1
2 3 1.0 1.0 1.0 0.5 1
3 3 2.0 2.0 2.0 0.5 2
"""


@pytest.fixture(autouse=True)
def mock_api_fields(mocker):
    """Mock the NeuroMorpho API fields endpoint to prevent network calls during tests."""
    mock_get = mocker.patch("neuromorphopy.query.request_url_get")

    def side_effect(url, **kwargs):
        mock_response = mocker.Mock()
        mock_response.is_success = True  # for httpx check
        if url.endswith("/neuron/fields"):
            mock_response.json.return_value = {
                "Neuron Fields": ["species", "brain_region", "cell_type"]
            }
        elif "/neuron/fields/" in url:
            field = url.split("/")[-1]
            values = {
                "species": ["mouse", "rat", "human"],
                "brain_region": ["neocortex", "hippocampus"],
                "cell_type": ["pyramidal"],
            }
            field_values = values.get(field, [])
            mock_response.json.return_value = {
                "fields": field_values,
                "page": {"totalPages": 1, "totalElements": len(field_values), "number": 0},
            }
        return mock_response

    mock_get.side_effect = side_effect
    return mock_get


@pytest.fixture
def mock_transport(mocker):
    """Route every NeuroMorphoClient request to a handler instead of the network.

    Call the fixture with a handler `(httpx.Request) -> httpx.Response`. It returns the list of
    requests that the client sent.
    """
    real_async_client = httpx.AsyncClient

    def install(handler):
        requests: list[httpx.Request] = []

        def record(request: httpx.Request) -> httpx.Response:
            requests.append(request)
            return handler(request)

        transport = httpx.MockTransport(record)
        mocker.patch(
            "neuromorphopy.api.httpx.AsyncClient",
            side_effect=lambda **kwargs: real_async_client(transport=transport, **kwargs),
        )
        return requests

    return install


@pytest.fixture(autouse=True)
def no_retry_delay(monkeypatch):
    """Retry at once in tests."""
    monkeypatch.setattr("neuromorphopy.api.RETRY_BASE_DELAY", 0.0)


@pytest.fixture(autouse=True)
def no_network(monkeypatch):
    """Fail any test that opens a real network connection."""

    def refuse(*args, **kwargs):
        raise RuntimeError("tests must not open network connections")

    monkeypatch.setattr(socket.socket, "connect", refuse)
    monkeypatch.setattr(socket.socket, "connect_ex", refuse)


@pytest.fixture(autouse=True)
def reset_package_logger():
    """Drop handlers that a CLI run attached to streams that close after the test."""
    yield
    logging.getLogger("neuromorphopy").handlers.clear()
