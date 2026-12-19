import httpx
import pytest
from typer.testing import CliRunner

import neuromorphopy
from neuromorphopy import DownloadSummary
from neuromorphopy.api import NeuroMorphoClient
from neuromorphopy.cli import app
from neuromorphopy.utils import request_url_get

EXPECTED_UA = f"neuromorphopy/{neuromorphopy.__version__}"


@pytest.mark.asyncio
async def test_async_requests_send_the_package_user_agent(mock_transport):
    page = {"_embedded": {"neuronResources": []}, "page": {"totalElements": 0}}
    requests = mock_transport(lambda request: httpx.Response(200, json=page))

    async with NeuroMorphoClient() as client:
        await client.search_neurons({"species": ["mouse"]}, show_progress=False)

    assert [r.headers["user-agent"] for r in requests] == [EXPECTED_UA]


def test_field_lookups_send_the_package_user_agent(mocker):
    seen = []
    real = httpx.Client

    def factory(**kwargs):
        def handler(request):
            seen.append(request.headers["user-agent"])
            return httpx.Response(200, json={})

        return real(**kwargs, transport=httpx.MockTransport(handler))

    mocker.patch("neuromorphopy.utils.api_utils.httpx.Client", side_effect=factory)

    request_url_get("https://neuromorpho.org/api/neuron/fields")

    assert seen == [EXPECTED_UA]


def test_client_default_concurrency_is_4():
    assert NeuroMorphoClient().max_concurrent == 4


def test_cli_concurrency_defaults_to_4_and_caps_at_16(tmp_path, mocker):
    query_file = tmp_path / "query.yaml"
    query_file.write_text("filters:\n  species: [mouse]\n")
    summary = DownloadSummary(written=0, skipped=0, failed=0, manifest_path=tmp_path / "m.csv")
    search = mocker.patch("neuromorphopy.cli.search_and_download", return_value=summary)
    args = ["download", str(query_file), "-o", str(tmp_path / "out"), "--no-log"]

    assert CliRunner().invoke(app, args).exit_code == 0
    assert search.call_args.kwargs["max_concurrent"] == 4
    assert CliRunner().invoke(app, [*args, "-c", "17"]).exit_code == 2
