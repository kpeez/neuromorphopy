import json

import pytest
import typer
import yaml

from neuromorphopy.cli import validate
from neuromorphopy.query import Query, QueryFields


def test_query_from_yaml_file(tmp_path, sample_query_dict):
    query_file = tmp_path / "query.yaml"
    with open(query_file, "w") as f:
        yaml.dump(sample_query_dict, f)

    query = Query.from_file(query_file)

    # Expected output matches the input filters + the special _sort key
    expected = sample_query_dict["filters"].copy()
    expected["_sort"] = {
        "field": sample_query_dict["sort"]["field"],
        "order": "desc",
    }

    assert query == expected


def test_query_from_json_file(tmp_path, sample_query_dict):
    query_file = tmp_path / "query.json"
    with open(query_file, "w") as f:
        json.dump(sample_query_dict, f)

    query = Query.from_file(query_file)
    assert isinstance(query, dict)
    assert "species" in query
    assert "_sort" in query


def test_validate_missing_filters(tmp_path):
    query_file = tmp_path / "bad_query.yaml"
    with open(query_file, "w") as f:
        yaml.dump({"sort": {}}, f)

    with pytest.raises(typer.Exit):
        validate(query_file, quiet=True)


def test_validate_invalid_sort_field(tmp_path):
    query_file = tmp_path / "bad_sort.yaml"
    with open(query_file, "w") as f:
        yaml.dump(
            {"filters": {"species": ["mouse"]}, "sort": {"field": "INVALID_FIELD", "order": "asc"}},
            f,
        )

    # validate() catches ValueError and raises typer.Exit
    with pytest.raises(typer.Exit):
        validate(query_file, quiet=True)


def _write_yaml(path, data):
    path.write_text(yaml.safe_dump(data))
    return path


def test_query_from_file_rejects_unknown_field(tmp_path):
    query_file = _write_yaml(tmp_path / "q.yaml", {"filters": {"speceis": ["mouse"]}})

    with pytest.raises(ValueError, match="speceis"):
        Query.from_file(query_file)


def test_query_from_file_rejects_invalid_value(tmp_path):
    query_file = _write_yaml(tmp_path / "q.yaml", {"filters": {"species": ["mouse", "dragon"]}})

    with pytest.raises(ValueError, match="dragon"):
        Query.from_file(query_file)


def test_query_from_file_rejects_unknown_sort_key(tmp_path):
    """`order: desc` was dropped without an error, so results came back ascending."""
    query_file = _write_yaml(
        tmp_path / "q.yaml",
        {"filters": {"species": ["mouse"]}, "sort": {"field": "species", "order": "desc"}},
    )

    with pytest.raises(ValueError, match="order"):
        Query.from_file(query_file)


def test_query_from_file_rejects_invalid_sort_field(tmp_path):
    query_file = _write_yaml(
        tmp_path / "q.yaml",
        {"filters": {"species": ["mouse"]}, "sort": {"field": "INVALID_FIELD"}},
    )

    with pytest.raises(ValueError, match="INVALID_FIELD"):
        Query.from_file(query_file)


def test_validate_rejects_unknown_field(tmp_path):
    query_file = _write_yaml(tmp_path / "q.yaml", {"filters": {"speceis": ["mouse"]}})

    with pytest.raises(typer.Exit):
        validate(query_file, quiet=True)


def test_get_values_reads_every_page(mock_api_fields, mocker):
    """brain_region has 1,261 values, more than one page; values past page 0 were rejected."""
    pages = [["neocortex", "hippocampus"], ["thalamus"]]

    def side_effect(url, params=None, **kwargs):
        response = mocker.Mock()
        if url.endswith("/neuron/fields"):
            response.json.return_value = {"Neuron Fields": ["brain_region"]}
        else:
            page = (params or {}).get("page", 0)
            response.json.return_value = {
                "fields": pages[page],
                "page": {"totalPages": 2, "totalElements": 3, "number": page},
            }
        return response

    mock_api_fields.side_effect = side_effect
    QueryFields.get_fields.cache_clear()
    QueryFields.get_values.cache_clear()
    try:
        assert QueryFields.get_values("brain_region") == {"neocortex", "hippocampus", "thalamus"}
    finally:
        QueryFields.get_fields.cache_clear()
        QueryFields.get_values.cache_clear()
