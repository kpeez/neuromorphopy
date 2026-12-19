import ssl

import httpx
import pytest
from typer.testing import CliRunner

from neuromorphopy import DownloadSummary
from neuromorphopy.api import NeuroMorphoClient
from neuromorphopy.cli import app
from neuromorphopy.utils import api_utils, request_url_get


def _captured_verify(mocker, target: str, client_class):
    captured = {}
    real = client_class

    def factory(**kwargs):
        captured.update(kwargs)
        transport = httpx.MockTransport(lambda request: httpx.Response(200, json={}))
        return real(**{**kwargs, "transport": transport})

    mocker.patch(target, side_effect=factory)
    return captured


@pytest.mark.asyncio
async def test_client_verifies_certificates_by_default(mocker):
    """The client used a context with no certificate or hostname checks."""
    captured = _captured_verify(mocker, "neuromorphopy.api.httpx.AsyncClient", httpx.AsyncClient)

    async with NeuroMorphoClient():
        pass

    assert captured["verify"] is True


@pytest.mark.asyncio
async def test_client_insecure_uses_the_legacy_context(mocker):
    captured = _captured_verify(mocker, "neuromorphopy.api.httpx.AsyncClient", httpx.AsyncClient)

    async with NeuroMorphoClient(insecure=True):
        pass

    assert isinstance(captured["verify"], ssl.SSLContext)
    assert captured["verify"].verify_mode == ssl.CERT_NONE


def test_field_lookups_verify_certificates_unless_insecure(mocker, monkeypatch):
    monkeypatch.setattr(api_utils, "_insecure_tls", False)
    captured = _captured_verify(mocker, "neuromorphopy.utils.api_utils.httpx.Client", httpx.Client)

    request_url_get("https://neuromorpho.org/api/neuron/fields")
    assert captured["verify"] is True

    api_utils.set_insecure_tls(True)
    request_url_get("https://neuromorpho.org/api/neuron/fields")
    assert captured["verify"].verify_mode == ssl.CERT_NONE


def test_cli_insecure_flag_reaches_the_client_and_field_lookups(tmp_path, mocker, monkeypatch):
    monkeypatch.setattr(api_utils, "_insecure_tls", False)
    query_file = tmp_path / "query.yaml"
    query_file.write_text("filters:\n  species: [mouse]\n")
    summary = DownloadSummary(written=0, skipped=0, failed=0, manifest_path=tmp_path / "m.csv")
    search = mocker.patch("neuromorphopy.cli.search_and_download", return_value=summary)

    result = CliRunner().invoke(
        app, ["download", str(query_file), "-o", str(tmp_path / "out"), "--no-log", "--insecure"]
    )

    assert result.exit_code == 0, result.output
    assert search.call_args.kwargs["insecure"] is True
    assert api_utils._insecure_tls is True
