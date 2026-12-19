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
    assert cleaned["cell_type"].iloc[0] == "layer_5_pyramidal_cell"
    assert cleaned["species"].iloc[0] == "mouse_rat"  # lower, replace " " with "_"


def test_clean_metadata_columns_keeps_ids_free_text_and_layers():
    """Every column but neuron_name was cleaned: ids became text, "layer 5" became "5"."""
    note = 'Fixed in 6.1. <a href=" dableFiles/previous/v6.1/x.CNG.swc ">here</a>.'
    df = pd.DataFrame(
        {
            "neuron_id": [1, 2],
            "neuron_name": ["cnic_001", "b"],
            "brain_region": [["neocortex", "layer 5"], ["Hippocampus", "CA1"]],
            "note": [note, None],
            "png_url": ["http://neuromorpho.org/images/imageFiles/Wearne_Hof/cnic_001.png", None],
            "archive": ["Wearne_Hof", None],
            "soma_surface": [834.0, None],
        }
    )

    cleaned = clean_metadata_columns(df)

    assert cleaned["neuron_id"].tolist() == [1, 2]
    assert cleaned["brain_region"].tolist() == ["neocortex, layer_5", "hippocampus, ca1"]
    assert cleaned["note"].iloc[0] == note
    assert cleaned["png_url"].iloc[0] == df["png_url"].iloc[0]
    assert cleaned["archive"].iloc[0] == "wearne_hof"
    assert pd.isna(cleaned["archive"].iloc[1])
    assert cleaned["soma_surface"].iloc[0] == 834.0


def test_group_path_parts():
    neuron = {"species": "mouse", "archive": "Allen/Institute"}

    assert group_path_parts(neuron, "species") == ["mouse"]
    assert group_path_parts(neuron, "archive") == ["Allen_Institute"]
    assert group_path_parts(neuron, "species,archive") == ["mouse", "Allen_Institute"]


def test_group_path_parts_joins_list_values():
    """List values became folders named like "['neocortex', 'layer 5']"."""
    neuron = {
        "brain_region": ["neocortex", "layer 5"],
        "cell_type": [],
        "strain": None,
        "x": 'a:b"c',
    }

    assert group_path_parts(neuron, "brain_region,cell_type,strain,x") == [
        "neocortex, layer 5",
        "unknown",
        "unknown",
        "a_b_c",
    ]


def test_request_url_get_error(mocker):
    real_client = httpx.Client
    transport = httpx.MockTransport(lambda request: httpx.Response(404, text="Not Found"))
    mocker.patch(
        "neuromorphopy.utils.api_utils.httpx.Client",
        side_effect=lambda **kwargs: real_client(transport=transport, **kwargs),
    )

    with pytest.raises(ValueError, match="Request failed: 404"):
        request_url_get("http://test.com")


def test_clean_metadata_columns_skips_lists_of_non_strings():
    """A list of dicts passed the text test and became the string '{a: b_c}'."""
    df = pd.DataFrame({"physical_integrity": [[{"a": "B C"}]], "species": [["Mouse"]]})

    cleaned = clean_metadata_columns(df)

    assert cleaned["physical_integrity"].iloc[0] == [{"a": "B C"}]
    assert cleaned["species"].iloc[0] == "mouse"


def test_group_path_parts_keeps_falsy_values_and_marks_missing_ones():
    """0, 0.0 and False became 'unknown', and NaN became 'nan'."""
    neuron = {
        "zero": 0,
        "zero_float": 0.0,
        "flag": False,
        "none": None,
        "nan": float("nan"),
        "na": pd.NA,
        "empty": "",
        "empty_list": [],
    }

    assert group_path_parts(neuron, ",".join(neuron)) == [
        "0",
        "0.0",
        "False",
        "unknown",
        "unknown",
        "unknown",
        "unknown",
        "unknown",
    ]


def test_group_path_parts_names_a_whitespace_only_value_unknown():
    """A whitespace-only value is not missing, but strips to an empty, unsafe folder name."""
    neuron = {"spaces": "   ", "space_list": [" "]}

    assert group_path_parts(neuron, "spaces,space_list") == ["unknown", "unknown"]


def test_group_path_parts_caps_long_values_and_keeps_them_distinct():
    """A cell_type over 255 bytes made the folder name too long (OSError errno 36)."""
    long_a = ["interneuron"] * 30
    long_b = [*long_a, "basket"]
    long_utf8 = "é" * 200  # 400 bytes

    (part_a,) = group_path_parts({"cell_type": long_a}, "cell_type")
    (part_b,) = group_path_parts({"cell_type": long_b}, "cell_type")
    (part_utf8,) = group_path_parts({"cell_type": long_utf8}, "cell_type")

    for part in (part_a, part_b, part_utf8):
        assert len(part.encode("utf-8")) <= 200
    assert part_a.startswith("interneuron, interneuron")
    assert part_a != part_b
    assert part_a == group_path_parts({"cell_type": list(long_a)}, "cell_type")[0]
    assert part_utf8.startswith("é")
    assert group_path_parts({"cell_type": "x" * 200}, "cell_type") == ["x" * 200]
