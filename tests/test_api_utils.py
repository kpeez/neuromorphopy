from pathlib import Path

import httpx
import pandas as pd
import pytest

from neuromorphopy.utils.api_utils import (
    clean_metadata_columns,
    generate_grouped_path,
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


def test_generate_grouped_path():
    base = Path("/data")
    neuron = {"species": "mouse", "archive": "Allen/Institute"}

    # Simple group
    path = generate_grouped_path(base, neuron, "species")
    assert path == base / "mouse"

    # Sanitization
    path = generate_grouped_path(base, neuron, "archive")
    assert path == base / "Allen_Institute"

    # Multiple levels
    path = generate_grouped_path(base, neuron, "species,archive")
    assert path == base / "mouse" / "Allen_Institute"


def test_request_url_get_error(mocker):
    real_client = httpx.Client
    transport = httpx.MockTransport(lambda request: httpx.Response(404, text="Not Found"))
    mocker.patch(
        "neuromorphopy.utils.api_utils.httpx.Client",
        side_effect=lambda **kwargs: real_client(transport=transport, **kwargs),
    )

    with pytest.raises(ValueError, match="Request failed: 404"):
        request_url_get("http://test.com")
