import asyncio
import csv
import os
import subprocess
import sys
import textwrap

import httpx
import pytest
from typer.testing import CliRunner

from neuromorphopy.api import NeuroMorphoClient
from neuromorphopy.cli import app
from neuromorphopy.io import download as download_module
from neuromorphopy.io.download import (
    MANIFEST_FILENAME,
    DownloadManifest,
    check_swc,
    safe_path,
    sha256_file,
    swc_url,
    write_atomic,
)

# Not UTF-8 (0xe9) and CRLF line ends: decoding and re-encoding the text changes these bytes.
SWC_BYTES = b"# caf\xe9 note\r\n1 1 0.0 0.0 0.0 1.0 -1\r\n2 3 1.0 1.0 1.0 0.5 1\r\n"
HTML_ERROR = b"<html><head><title>Error</title></head><body>Sorry</body></html>"


def _manifest(output_dir) -> dict[str, dict[str, str]]:
    with (output_dir / MANIFEST_FILENAME).open(newline="") as fh:
        return {row["neuron_name"]: row for row in csv.DictReader(fh)}


async def _download(neurons, output_dir, **kwargs):
    async with NeuroMorphoClient() as client:
        return await client.download_neurons(neurons, output_dir, show_progress=False, **kwargs)


def test_swc_url_uses_lowercase_archive_and_quoted_names():
    assert swc_url("Allen Cell Types", "941935110_transformed") == (
        "https://neuromorpho.org/dableFiles/allen%20cell%20types/CNG%20version/"
        "941935110_transformed.CNG.swc"
    )
    assert swc_url("Wong", "WT-9") == (
        "https://neuromorpho.org/dableFiles/wong/CNG%20version/WT-9.CNG.swc"
    )


def test_check_swc_rejects_html_and_empty_bodies():
    assert check_swc(SWC_BYTES) == (True, 2, 0)
    assert check_swc(b"1 1 0 0 0 1 -1\nnot numbers here at all x y\n") == (True, 2, 1)
    assert check_swc(HTML_ERROR)[0] is False
    assert check_swc(b"  \n")[0] is False
    assert check_swc(b"# only comments\n")[0] is False


def test_check_swc_rejects_a_body_with_no_swc_data_line():
    """A plain-text error page passed as SWC, because any non-comment line counted."""
    assert check_swc(b"Service Temporarily Unavailable\n") == (False, 1, 1)
    assert check_swc(b"1 1 0 0 0 1\n")[0] is False  # 6 fields, not 7


@pytest.mark.asyncio
async def test_download_writes_server_bytes_from_the_direct_url(mock_transport, tmp_path):
    requests = mock_transport(lambda request: httpx.Response(200, content=SWC_BYTES))
    neuron = {"neuron_id": 7, "neuron_name": "WT-9", "archive": "Wong"}

    summary = await _download([neuron], tmp_path)

    assert (tmp_path / "downloads" / "WT-9.swc").read_bytes() == SWC_BYTES
    assert [str(r.url) for r in requests] == [swc_url("Wong", "WT-9")]
    assert (summary.written, summary.skipped, summary.failed) == (1, 0, 0)
    row = _manifest(tmp_path)["WT-9"]
    assert row["ok"] == "True"
    assert row["path"] == "downloads/WT-9.swc"
    assert row["bytes"] == str(len(SWC_BYTES))


@pytest.mark.asyncio
async def test_download_retries_html_200(mock_transport, tmp_path):
    """An HTTP 200 error page was written to disk as if it were the SWC file."""
    responses = [httpx.Response(200, content=HTML_ERROR), httpx.Response(200, content=SWC_BYTES)]
    requests = mock_transport(lambda request: responses.pop(0))

    summary = await _download([{"neuron_name": "a", "archive": "X"}], tmp_path)

    assert len(requests) == 2
    assert summary.written == 1
    assert (tmp_path / "downloads" / "a.swc").read_bytes() == SWC_BYTES
    assert _manifest(tmp_path)["a"]["attempts"] == "2"


@pytest.mark.asyncio
async def test_download_never_writes_a_non_swc_body(mock_transport, tmp_path):
    requests = mock_transport(lambda request: httpx.Response(200, content=HTML_ERROR))

    summary = await _download([{"neuron_name": "a", "archive": "X"}], tmp_path)

    assert len(requests) == 6
    assert summary.failed == 1
    assert list((tmp_path / "downloads").iterdir()) == []
    assert _manifest(tmp_path)["a"]["ok"] == "False"


@pytest.mark.asyncio
async def test_download_records_404_once(mock_transport, tmp_path):
    requests = mock_transport(lambda request: httpx.Response(404, content=HTML_ERROR))

    summary = await _download([{"neuron_name": "a", "archive": "X"}], tmp_path)

    assert len(requests) == 1
    assert (summary.written, summary.failed) == (0, 1)
    row = _manifest(tmp_path)["a"]
    assert (row["http_status"], row["ok"], row["error"]) == ("404", "False", "HTTP 404")


@pytest.mark.asyncio
async def test_download_retries_server_errors_and_timeouts(mock_transport, tmp_path):
    responses = [
        httpx.ReadTimeout("slow"),
        httpx.Response(503),
        httpx.Response(200, content=SWC_BYTES),
    ]

    def handler(request):
        response = responses.pop(0)
        if isinstance(response, Exception):
            raise response
        return response

    mock_transport(handler)

    summary = await _download([{"neuron_name": "a", "archive": "X"}], tmp_path)

    assert summary.written == 1


@pytest.mark.asyncio
async def test_rerun_skips_verified_files_and_retries_the_rest(mock_transport, tmp_path):
    neurons = [{"neuron_name": "good", "archive": "X"}, {"neuron_name": "missing", "archive": "X"}]

    def handler(request):
        if "missing" in request.url.path:
            return httpx.Response(404)
        return httpx.Response(200, content=SWC_BYTES)

    mock_transport(handler)
    first = await _download(neurons, tmp_path)
    assert (first.written, first.skipped, first.failed) == (1, 0, 1)

    requests = mock_transport(handler)
    second = await _download(neurons, tmp_path)
    assert (second.written, second.skipped, second.failed) == (0, 1, 1)
    assert [r.url.path.rsplit("/", 1)[-1] for r in requests] == ["missing.CNG.swc"]

    (tmp_path / "downloads" / "good.swc").write_bytes(b"1 1 0 0 0 1 -1\n")  # changed on disk
    requests = mock_transport(handler)
    third = await _download(neurons, tmp_path)
    assert (third.written, third.skipped, third.failed) == (1, 0, 1)
    assert len(requests) == 2
    assert (tmp_path / "downloads" / "good.swc").read_bytes() == SWC_BYTES


@pytest.mark.asyncio
async def test_download_without_archive_fails_without_a_request(mock_transport, tmp_path):
    requests = mock_transport(lambda request: httpx.Response(200, content=SWC_BYTES))

    summary = await _download([{"neuron_name": "a"}], tmp_path)

    assert requests == []
    assert summary.failed == 1


def test_cli_download_exits_nonzero_when_a_download_fails(tmp_path, mock_transport):
    query_file = tmp_path / "query.yaml"
    query_file.write_text("filters:\n  species: [mouse]\n")
    records = [
        {"neuron_id": 1, "neuron_name": "good", "archive": "X"},
        {"neuron_id": 2, "neuron_name": "missing", "archive": "X"},
    ]

    def handler(request):
        if request.url.path.startswith("/api/"):
            return httpx.Response(
                200,
                json={"_embedded": {"neuronResources": records}, "page": {"totalElements": 2}},
            )
        if "missing" in request.url.path:
            return httpx.Response(404)
        return httpx.Response(200, content=SWC_BYTES)

    mock_transport(handler)

    result = CliRunner().invoke(
        app, ["download", str(query_file), "-o", str(tmp_path / "out"), "--no-log"]
    )

    assert result.exit_code == 1
    assert "Wrote 1 files" in result.output
    assert "failed 1" in result.output


@pytest.mark.asyncio
async def test_download_never_writes_outside_the_output_dir(mock_transport, tmp_path):
    """Server-supplied names and group values went into the path unchecked."""
    output_dir = tmp_path / "a" / "out"
    requests = mock_transport(lambda request: httpx.Response(200, content=SWC_BYTES))
    neurons = [
        {"neuron_name": "../escape", "archive": "X"},
        {"neuron_name": "../../../escape", "archive": "X"},
        {"neuron_name": str(tmp_path / "absolute"), "archive": "X"},
        {"neuron_name": "ok", "archive": ".."},
    ]

    summary = await _download(neurons, output_dir, group_by="archive")

    assert (summary.written, summary.failed) == (0, 4)
    assert requests == []
    written = sorted(p.relative_to(tmp_path).as_posix() for p in tmp_path.rglob("*") if p.is_file())
    assert written == ["a/out/download_manifest.csv"]
    rows = _manifest(output_dir)
    assert len(rows) == 4
    for row in rows.values():
        assert row["ok"] == "False"
        assert row["error"].startswith("not written: unsafe path component")


@pytest.mark.asyncio
async def test_download_groups_an_empty_value_under_unknown(mock_transport, tmp_path):
    """An empty group value became an empty path component, so the neuron always failed."""
    mock_transport(lambda request: httpx.Response(200, content=SWC_BYTES))
    neuron = {"neuron_name": "ACC1", "archive": "X", "species": "mouse", "scientific_name": ""}

    summary = await _download([neuron], tmp_path, group_by="species,scientific_name")

    assert (summary.written, summary.failed) == (1, 0)
    path = tmp_path / "downloads" / "mouse" / "unknown" / "ACC1.swc"
    assert path.read_bytes() == SWC_BYTES
    assert _manifest(tmp_path)["ACC1"]["path"] == "downloads/mouse/unknown/ACC1.swc"


@pytest.mark.parametrize(
    "name", ["D'Angelo_cell", "cell (1)+[2]", "WT-9", "a..b", "...", "name with space"]
)
def test_safe_path_accepts_real_neuron_names(tmp_path, name):
    assert safe_path(tmp_path, "Allen Cell Types", f"{name}.swc").parent.name == "Allen Cell Types"


def test_safe_path_rejects_a_symlink_that_leaves_the_base(tmp_path):
    base = tmp_path / "downloads"
    base.mkdir()
    (base / "link").symlink_to(tmp_path)

    with pytest.raises(ValueError, match="outside"):
        safe_path(base, "link", "a.swc")


@pytest.mark.asyncio
async def test_download_retries_http_429(mock_transport, tmp_path):
    responses = [httpx.Response(429), httpx.Response(200, content=SWC_BYTES)]
    requests = mock_transport(lambda request: responses.pop(0))

    summary = await _download([{"neuron_name": "a", "archive": "X"}], tmp_path)

    assert len(requests) == 2
    assert summary.written == 1
    assert _manifest(tmp_path)["a"]["attempts"] == "2"


@pytest.mark.asyncio
async def test_one_neuron_error_does_not_end_the_run(mock_transport, mocker, tmp_path):
    """A broken gzip body or a failed disk write ended the run and lost the other rows."""

    def handler(request):
        if "broken_gzip" in request.url.path:
            return httpx.Response(
                200, stream=httpx.ByteStream(b"not gzip"), headers={"Content-Encoding": "gzip"}
            )
        return httpx.Response(200, content=SWC_BYTES)

    mock_transport(handler)

    def write_or_fail(path, data):
        if path.name == "disk_full.swc":
            raise OSError(28, "No space left on device")
        write_atomic(path, data)

    mocker.patch("neuromorphopy.api.write_atomic", side_effect=write_or_fail)
    names = ["broken_gzip", "disk_full", "c", "d", "e"]

    summary = await _download([{"neuron_name": n, "archive": "X"} for n in names], tmp_path)

    assert (summary.written, summary.skipped, summary.failed) == (3, 0, 2)
    rows = _manifest(tmp_path)
    assert sorted(rows) == sorted(names)
    assert rows["broken_gzip"]["ok"] == "False"
    assert rows["broken_gzip"]["error"].startswith("DecodingError: ")
    assert rows["disk_full"]["ok"] == "False"
    assert rows["disk_full"]["error"] == "OSError: [Errno 28] No space left on device"
    assert rows["disk_full"]["path"] == "downloads/disk_full.swc"
    assert {rows[n]["ok"] for n in ("c", "d", "e")} == {"True"}


def test_write_atomic_failure_keeps_the_old_file_and_leaves_no_temp_file(mocker, tmp_path):
    path = tmp_path / "a.swc"
    path.write_bytes(b"old")
    mocker.patch.object(download_module.os, "fsync", side_effect=OSError(5, "I/O error"))

    with pytest.raises(OSError, match="I/O error"):
        write_atomic(path, SWC_BYTES)

    assert path.read_bytes() == b"old"
    assert [p.name for p in tmp_path.iterdir()] == ["a.swc"]


def test_manifest_save_failure_keeps_the_old_file_and_leaves_no_temp_file(mocker, tmp_path):
    manifest_path = tmp_path / MANIFEST_FILENAME
    manifest = DownloadManifest(manifest_path)
    manifest.append({"neuron_name": "a", "ok": True})
    before = manifest_path.read_bytes()
    mocker.patch.object(download_module.os, "replace", side_effect=OSError(28, "No space"))

    with pytest.raises(OSError, match="No space"):
        manifest.save()

    assert manifest_path.read_bytes() == before
    assert [p.name for p in tmp_path.iterdir()] == [MANIFEST_FILENAME]


KILLED_RUN = textwrap.dedent(
    """
    import asyncio, os, sys
    from pathlib import Path
    from unittest import mock

    import httpx

    from neuromorphopy.api import NeuroMorphoClient

    served = []

    def handler(request):
        if len(served) == 2:
            os._exit(9)  # killed while it fetches the third file
        served.append(request)
        return httpx.Response(200, content=b"1 1 0 0 0 1 -1\\n")

    real_client = httpx.AsyncClient
    transport = httpx.MockTransport(handler)

    async def main():
        with mock.patch(
            "neuromorphopy.api.httpx.AsyncClient",
            side_effect=lambda **kw: real_client(transport=transport, **kw),
        ):
            async with NeuroMorphoClient(max_concurrent=1) as client:
                neurons = [{"neuron_name": n, "archive": "X"} for n in ("a", "b", "c")]
                await client.download_neurons(neurons, Path(sys.argv[1]), show_progress=False)

    asyncio.run(main())
    """
)


def test_killed_run_keeps_the_rows_of_finished_files(mock_transport, tmp_path):
    """A run killed after 2 of 3 files keeps 2 ok rows, so a rerun fetches only the third."""
    run = subprocess.run(
        [sys.executable, "-c", KILLED_RUN, str(tmp_path)],
        capture_output=True,
        env={**os.environ, "PYTHONPATH": os.pathsep.join(sys.path)},
        check=False,
    )
    assert run.returncode == 9, run.stderr.decode()
    rows = _manifest(tmp_path)
    assert sorted(rows) == ["a", "b"]
    assert {row["ok"] for row in rows.values()} == {"True"}

    requests = mock_transport(lambda request: httpx.Response(200, content=b"1 1 0 0 0 1 -1\n"))
    neurons = [{"neuron_name": n, "archive": "X"} for n in ("a", "b", "c")]
    summary = asyncio.run(_download(neurons, tmp_path))

    assert (summary.written, summary.skipped, summary.failed) == (1, 2, 0)
    assert [r.url.path.rsplit("/", 1)[-1] for r in requests] == ["c.CNG.swc"]


def test_manifest_load_drops_a_torn_last_line(tmp_path):
    """A run killed mid-append left `2,go`, which loaded as a row for a neuron named `go`."""
    swc_path = tmp_path / "downloads" / "a.swc"
    swc_path.parent.mkdir()
    swc_path.write_bytes(SWC_BYTES)
    manifest_path = tmp_path / MANIFEST_FILENAME
    row = {"neuron_name": "a", "path": "downloads/a.swc", "sha256": sha256_file(swc_path)}
    DownloadManifest(manifest_path).append({**row, "neuron_id": 1, "ok": True})
    with manifest_path.open("a", encoding="utf-8") as fh:
        fh.write("2,go")

    reloaded = DownloadManifest(manifest_path)

    assert list(reloaded.rows) == ["a"]
    assert reloaded.is_verified("a", swc_path, "downloads/a.swc")
    assert sorted(_manifest(tmp_path)) == ["a"]


@pytest.mark.asyncio
async def test_download_groups_by_a_value_longer_than_a_file_name(mock_transport, tmp_path):
    mock_transport(lambda request: httpx.Response(200, content=SWC_BYTES))
    neuron = {"neuron_name": "a", "archive": "X", "cell_type": ["interneuron"] * 30}

    summary = await _download([neuron], tmp_path, group_by="cell_type")

    assert (summary.written, summary.failed) == (1, 0)
    (written,) = (tmp_path / "downloads").rglob("a.swc")
    assert written.read_bytes() == SWC_BYTES
