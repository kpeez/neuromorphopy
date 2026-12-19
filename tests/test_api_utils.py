import httpx
import pandas as pd
import pytest

from neuromorphopy.utils.api_utils import (
    clean_metadata_columns,
    group_path_parts,
    request_url_get,
)


def test_clean_metadata_columns():
    df = pd.DataFrame(
        {
            "neuron_name": ["Neuron1"],
            "brain_region": ["['neocortex']"],
            "cell_type": ["layer 5 pyramidal cell"],
            "species": ["Mouse Rat"],
        }
    )

    cleaned = clean_metadata_columns(df)

    assert cleaned["brain_region"].iloc[0] == "neocortex"  # strip []
    assert cleaned["cell_type"].iloc[0] == "5_pyramidal_cell"  # replace "layer "
    assert cleaned["species"].iloc[0] == "mouse_rat"  # lower, replace " " with "_"


def test_group_path_parts():
    neuron = {"species": "mouse", "archive": "Allen/Institute"}

    assert group_path_parts(neuron, "species") == ["mouse"]
    assert group_path_parts(neuron, "archive") == ["Allen_Institute"]
    assert group_path_parts(neuron, "species,archive") == ["mouse", "Allen_Institute"]


def test_request_url_get_error(mocker):
    real_client = httpx.Client
    transport = httpx.MockTransport(lambda request: httpx.Response(404, text="Not Found"))
    mocker.patch(
        "neuromorphopy.utils.api_utils.httpx.Client",
        side_effect=lambda **kwargs: real_client(transport=transport, **kwargs),
    )

    with pytest.raises(ValueError, match="Request failed: 404"):
        request_url_get("http://test.com")
