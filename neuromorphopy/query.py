import json
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Any

import yaml
from pydantic import BaseModel, ConfigDict, Field

from .exceptions import ApiError, ValidationError
from .utils import NEUROMORPHO_API, request_url_get

# The field-values endpoint accepts at least 1,000 values per page; brain_region has 1,261.
FIELD_VALUES_PAGE_SIZE = 1000


class Query:
    """Build and validate NeuroMorpho queries."""

    def __init__(self, insecure: bool = False) -> None:
        """Start an empty query.

        Args:
            insecure: Use the legacy TLS context, with no certificate checks, for the field
                lookups that validate filters and sort fields.
        """
        self._config = QueryConfig()
        self._insecure = insecure

    @classmethod
    def from_file(cls, path: Path | str, insecure: bool = False) -> dict[str, list[str]]:
        """Create and build query directly from JSON or YAML file.

        Args:
            path: Path to a JSON or YAML query file
            insecure: Use the legacy TLS context, with no certificate checks, for the field
                lookups that validate the query.
        """
        path = Path(path)

        if not path.exists():
            raise FileNotFoundError(f"Config file not found: {path}")

        if path.suffix.lower() in {".yml", ".yaml"}:
            data = yaml.safe_load(path.read_text())
        elif path.suffix.lower() == ".json":
            data = json.loads(path.read_text())
        else:
            raise ValueError("Config file must be JSON or YAML")

        config = QueryConfig.model_validate(data)
        for field, values in config.filters.items():
            config.validate_field(field, values, insecure=insecure)
        if config.sort and config.sort.field not in QueryFields.get_fields(insecure=insecure):
            raise ValueError(f"Invalid sort field: {config.sort.field}")
        builder = cls(insecure=insecure)
        builder._config = config
        return builder.build()

    def filter(self, field: str, values: str | list[str]) -> "Query":
        """Add a filter with validation."""
        if isinstance(values, str):
            values = [values]

        self._config.validate_field(field, values, insecure=self._insecure)
        filters = dict(self._config.filters)
        filters[field] = values
        self._config = QueryConfig(filters=filters, sort=self._config.sort)
        return self

    def sort(self, field: str, ascending: bool = True) -> "Query":
        """Add sorting with validation."""
        if field not in QueryFields.get_fields(insecure=self._insecure):
            raise ValueError(f"Invalid field: {field}")

        self._config = QueryConfig(
            filters=self._config.filters, sort=QuerySort(field=field, ascending=ascending)
        )
        return self

    def build(self) -> dict[str, Any]:
        """Build the final query dictionary."""
        query: dict[str, Any] = dict(self._config.filters)
        if self._config.sort:
            query["_sort"] = {"field": self._config.sort.field, "order": self._config.sort.order}

        return query


class QueryFields:
    """Helper class for accessing NeuroMorpho query field information."""

    @classmethod
    @lru_cache(maxsize=1)
    def get_fields(cls, insecure: bool = False) -> set[str]:
        """Get all valid query fields from NeuroMorpho API.

        Args:
            insecure: Use the legacy TLS context, which skips certificate checks
        """
        response = request_url_get(f"{NEUROMORPHO_API}/neuron/fields", insecure=insecure)
        return set(response.json()["Neuron Fields"])

    @classmethod
    @lru_cache(maxsize=100)
    def get_values(cls, field: str, insecure: bool = False) -> set[str]:
        """Get valid values for a specific field.

        Args:
            field: A field name from `get_fields`
            insecure: Use the legacy TLS context, which skips certificate checks
        """
        if field not in cls.get_fields(insecure=insecure):
            raise ValidationError(f"Invalid field: {field}")

        values: list[str] = []
        try:
            page, total_pages = 0, 1
            while page < total_pages:
                data = request_url_get(
                    f"{NEUROMORPHO_API}/neuron/fields/{field}",
                    params={"page": page, "size": FIELD_VALUES_PAGE_SIZE},
                    insecure=insecure,
                ).json()
                values.extend(data["fields"])
                total_pages = data["page"]["totalPages"]
                page += 1
            total = data["page"]["totalElements"]
        except Exception as err:
            raise ApiError(f"Failed to fetch values for field {field}: {err!s}") from err
        if len(values) != total:
            raise ApiError(f"Got {len(values)} values for field {field}, expected {total}")
        return set(values)

    @classmethod
    def describe(cls, insecure: bool = False) -> dict[str, set[str]]:
        """Get all fields and their valid values.

        Args:
            insecure: Use the legacy TLS context, which skips certificate checks
        """
        return {
            field: cls.get_values(field, insecure=insecure)
            for field in cls.get_fields(insecure=insecure)
        }


@dataclass
class QueryFilter:
    field: str
    values: list[str]


class QuerySort(BaseModel):
    """Sort order. Query files use `sort: {field: <field>, ascending: true|false}`."""

    model_config = ConfigDict(extra="forbid")

    field: str
    ascending: bool = True

    @property
    def order(self) -> str:
        return "asc" if self.ascending else "desc"


class QueryConfig(BaseModel):
    """Query configuration with validation."""

    model_config = ConfigDict(extra="forbid")

    filters: dict[str, list[str]] = Field(default_factory=dict)
    sort: QuerySort | None = None

    @staticmethod
    def validate_field(field: str, values: list[str], insecure: bool = False) -> None:
        """Validate a single field and its values."""
        if field not in QueryFields.get_fields(insecure=insecure):
            raise ValueError(f"Invalid field: {field}")

        valid_values = QueryFields.get_values(field, insecure=insecure)
        invalid_values = set(values) - valid_values
        if invalid_values:
            raise ValueError(
                f"Invalid values for {field}: {invalid_values}\nValid values are: {valid_values}"
            )
