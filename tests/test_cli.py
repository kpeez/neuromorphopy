import json

import httpx
import typer
import yaml
from typer.testing import CliRunner

from neuromorphopy import DownloadSummary
from neuromorphopy.cli import app

runner = CliRunner()


def test_preview_invalid_query(tmp_path, mocker):
    query_file = tmp_path / "invalid.yaml"
    query_file.touch()

    # Mock validation failure
    mocker.patch("neuromorphopy.cli.validate", side_effect=typer.Exit(code=1))

    result = runner.invoke(app, ["preview", str(query_file)])
    assert result.exit_code == 1


def test_download_calls_search(tmp_path, mocker, sample_query_dict):
    query_file = tmp_path / "query.yaml"
    with open(query_file, "w") as f:
        yaml.dump(sample_query_dict, f)

    # Mock validate to pass
    mocker.patch("neuromorphopy.cli.validate", return_value=(True, None))
    # Mock Query.from_file to return sample dict
    mocker.patch("neuromorphopy.cli.Query.from_file", return_value={"species": ["mouse"]})
    # Mock setup_logging to avoid file IO
    mocker.patch("neuromorphopy.cli.setup_logging")
    mock_get_logger = mocker.patch("neuromorphopy.cli.get_logger")
    mock_logger = mock_get_logger.return_value

    # Mock search_and_download
    summary = DownloadSummary(written=10, skipped=0, failed=0, manifest_path=tmp_path / "m.csv")
    mock_search = mocker.patch("neuromorphopy.cli.search_and_download", return_value=summary)

    result = runner.invoke(app, ["download", str(query_file)])

    assert result.exit_code == 0
    mock_search.assert_called_once()
    # Verify logger.info was called with completion message
    assert mock_logger.info.call_count >= 2
    mock_logger.info.assert_any_call("Download complete!")


def test_preview_sends_two_field_query_as_post_body(tmp_path, mock_transport):
    query_file = tmp_path / "query.yaml"
    query_file.write_text(
        yaml.safe_dump(
            {
                "filters": {"species": ["rat"], "brain_region": ["neocortex"]},
                "sort": {"field": "species", "ascending": False},
            }
        )
    )
    page = {"_embedded": {"neuronResources": [{"neuron_name": "a"}]}, "page": {"totalElements": 1}}
    requests = mock_transport(lambda request: httpx.Response(200, json=page))

    result = runner.invoke(app, ["preview", str(query_file)])

    assert result.exit_code == 0, result.output
    assert [(r.method, r.url.path) for r in requests] == [("POST", "/api/neuron/select")]
    assert json.loads(requests[0].content) == {"species": ["rat"], "brain_region": ["neocortex"]}
    assert requests[0].url.params["sort"] == "species,desc"


def test_download_exits_nonzero_when_count_request_fails(tmp_path, mock_transport):
    query_file = tmp_path / "query.yaml"
    query_file.write_text(yaml.safe_dump({"filters": {"species": ["mouse"]}}))
    mock_transport(lambda request: httpx.Response(503, text="Service Unavailable"))

    result = runner.invoke(
        app, ["download", str(query_file), "-o", str(tmp_path / "out"), "--no-log"]
    )

    assert result.exit_code == 1
    assert "Downloaded 0" not in result.output


def test_download_with_invalid_query_exits_1_with_the_reason(tmp_path):
    """A validation failure raised UnboundLocalError: logger was bound after validate()."""
    query_file = tmp_path / "query.yaml"
    query_file.write_text(yaml.safe_dump({"filters": {"speceis": ["mouse"]}}))

    result = runner.invoke(app, ["download", str(query_file), "-o", str(tmp_path / "out")])

    assert result.exit_code == 1
    assert isinstance(result.exception, SystemExit)
    assert "speceis" in result.output
