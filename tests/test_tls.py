import ssl

import httpx
import pytest
from typer.testing import CliRunner

from neuromorphopy import DownloadSummary, Query, QueryFields
from neuromorphopy.api import NeuroMorphoClient
from neuromorphopy.cli import app
from neuromorphopy.utils import request_url_get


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


def test_field_lookups_verify_certificates_unless_insecure(mocker):
    captured = _captured_verify(mocker, "neuromorphopy.utils.api_utils.httpx.Client", httpx.Client)

    request_url_get("https://neuromorpho.org/api/neuron/fields")
    assert captured["verify"] is True

    request_url_get("https://neuromorpho.org/api/neuron/fields", insecure=True)
    assert captured["verify"].verify_mode == ssl.CERT_NONE


def test_cli_download_insecure_reaches_search_and_download(tmp_path, mocker):
    query_file = tmp_path / "query.yaml"
    query_file.write_text("filters:\n  species: [mouse]\n")
    summary = DownloadSummary(written=0, skipped=0, failed=0, manifest_path=tmp_path / "m.csv")
    search = mocker.patch("neuromorphopy.cli.search_and_download", return_value=summary)

    result = CliRunner().invoke(
        app, ["download", str(query_file), "-o", str(tmp_path / "out"), "--no-log", "--insecure"]
    )

    assert result.exit_code == 0, result.output
    assert search.call_args.kwargs["insecure"] is True


@pytest.fixture
def tls_log(mocker):
    """Serve the field lookups and searches locally, and log each client's `verify` value.

    Returns a dict with the `verify` values of the sync clients (field lookups) and the async
    clients (searches and downloads), in creation order.
    """
    log: dict[str, list] = {"sync": [], "async": []}
    fields = {"species": ["mouse", "rat"], "brain_region": ["neocortex"]}

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path == "/api/neuron/fields":
            return httpx.Response(200, json={"Neuron Fields": list(fields)})
        if path.startswith("/api/neuron/fields/"):
            values = fields[path.rsplit("/", 1)[-1]]
            page = {"totalPages": 1, "totalElements": len(values), "number": 0}
            return httpx.Response(200, json={"fields": values, "page": page})
        if path.startswith("/dableFiles/"):
            return httpx.Response(200, content=b"1 1 0 0 0 1 -1\n")
        neurons = [{"neuron_id": 1, "neuron_name": "n1", "archive": "X"}]
        return httpx.Response(
            200, json={"_embedded": {"neuronResources": neurons}, "page": {"totalElements": 1}}
        )

    def factory(kind, real):
        def make(**kwargs):
            log[kind].append(kwargs["verify"])
            return real(**{**kwargs, "transport": httpx.MockTransport(handler)})

        return make

    mocker.patch("neuromorphopy.query.request_url_get", request_url_get)  # undo the conftest mock
    mocker.patch(
        "neuromorphopy.utils.api_utils.httpx.Client", side_effect=factory("sync", httpx.Client)
    )
    mocker.patch(
        "neuromorphopy.api.httpx.AsyncClient", side_effect=factory("async", httpx.AsyncClient)
    )
    QueryFields.get_fields.cache_clear()
    QueryFields.get_values.cache_clear()
    yield log
    QueryFields.get_fields.cache_clear()
    QueryFields.get_values.cache_clear()


def _is_insecure(verify) -> bool:
    return isinstance(verify, ssl.SSLContext) and verify.verify_mode == ssl.CERT_NONE


@pytest.mark.parametrize("insecure", [False, True])
@pytest.mark.parametrize(
    "command",
    [["fields"], ["fields", "species"], ["preview"], ["download"]],
    ids=["fields", "fields-values", "preview", "download"],
)
def test_cli_insecure_flag_reaches_every_request(tls_log, tmp_path, command, insecure):
    """No test failed when `--insecure` was dropped from `fields` or `preview`."""
    query_file = tmp_path / "query.yaml"
    query_file.write_text("filters:\n  species: [mouse]\n  brain_region: [neocortex]\n")
    args = list(command)
    if command[0] != "fields":
        args += [str(query_file), "-o", str(tmp_path / "out")]
    if command[0] == "download":
        args.append("--no-log")
    if insecure:
        args.append("--insecure")

    result = CliRunner().invoke(app, args)

    assert result.exit_code == 0, result.output
    assert tls_log["sync"], "no field lookup was made"
    if command[0] != "fields":
        assert tls_log["async"], "no search request was made"
    for verify in tls_log["sync"] + tls_log["async"]:
        assert _is_insecure(verify) if insecure else verify is True


def test_insecure_cli_command_does_not_leak_into_later_lookups(tls_log):
    """`--insecure` set a process-wide switch that later in-process lookups kept using."""
    assert CliRunner().invoke(app, ["fields", "--insecure"]).exit_code == 0
    QueryFields.get_fields.cache_clear()

    QueryFields.get_fields()

    assert _is_insecure(tls_log["sync"][0])
    assert tls_log["sync"][-1] is True


@pytest.mark.parametrize("insecure", [False, True])
def test_describe_passes_insecure_to_every_lookup(tls_log, insecure):
    described = QueryFields.describe(insecure=insecure)

    assert described == {"species": {"mouse", "rat"}, "brain_region": {"neocortex"}}
    for verify in tls_log["sync"]:
        assert _is_insecure(verify) if insecure else verify is True
    assert len(tls_log["sync"]) == 3  # the field list, then the values of each field


def test_library_insecure_reaches_query_validation(tls_log, tmp_path):
    """`insecure=True` reached only the async client, never the query field lookups."""
    query_file = tmp_path / "query.yaml"
    query_file.write_text("filters:\n  species: [mouse]\nsort:\n  field: species\n")

    query = Query.from_file(query_file, insecure=True)
    values = QueryFields.get_values("brain_region", insecure=True)
    built = Query(insecure=True).filter("species", "rat").sort("brain_region").build()

    assert query["species"] == ["mouse"]
    assert values == {"neocortex"}
    assert built["_sort"] == {"field": "brain_region", "order": "asc"}
    assert tls_log["sync"]
    assert all(_is_insecure(verify) for verify in tls_log["sync"])
