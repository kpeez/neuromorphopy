"""Utility functions for NeuroMorpho API.

This module handles API communication with NeuroMorpho.org, including special SSL handling
required due to their server configuration.

SSL Configuration:
    The NeuroMorpho.org server uses older SSL settings that require specific handling:
    1. Weak DH keys that modern Python rejects by default
    2. Self-signed certificates in the certificate chain
    3. Multiple layers of SSL verification that need to be disabled

    To handle this, we:
        - Use a custom SSLContext with weaker security settings
        - Disable certificate verification
        - Configure ciphers to accept weaker DH keys

Note:
    While disabling SSL verification is generally not recommended, it's necessary
    for accessing the NeuroMorpho data API.
"""

import ssl
from typing import Any

import httpx
import pandas as pd

NEUROMORPHO = "https://neuromorpho.org"
NEUROMORPHO_API = "https://neuromorpho.org/api"
NEURON_INFO = f"{NEUROMORPHO}/neuron_info.jsp?neuron_name="


def get_neuromorpho_ssl_context() -> ssl.SSLContext:
    """Create an SSL context compatible with NeuroMorpho's legacy security settings."""
    context = ssl.create_default_context()
    context.check_hostname = False
    context.verify_mode = ssl.CERT_NONE
    # Allow weak DH keys (SECLEVEL=1)
    context.set_ciphers("DEFAULT:@SECLEVEL=1")
    return context


def request_url_get(url: str, **kwargs: Any) -> httpx.Response:
    """Send a GET request with a short-lived client, for the synchronous field lookups."""
    with httpx.Client(
        verify=get_neuromorpho_ssl_context(), timeout=60.0, follow_redirects=True
    ) as client:
        response = client.get(url, **kwargs)
    _check_response_validity(response)
    return response


def _check_response_validity(response: httpx.Response) -> None:
    """Check if response is valid."""
    if not response.is_success:
        raise ValueError(f"Request failed: {response.status_code} - {response.text}")


# Free text and case-sensitive URLs, which the cleaning would corrupt.
UNCLEANED_COLUMNS = frozenset({"neuron_name", "note", "png_url"})


def clean_metadata_columns(metadata: pd.DataFrame) -> pd.DataFrame:
    """Normalize text metadata: join list values, then lowercase and join words with `_`.

    Cleans only columns whose values are all strings or lists of strings, except the columns
    in `UNCLEANED_COLUMNS`. Numbers, dictionaries, and missing values are kept as they are.
    """
    df = metadata.copy()
    for col_name in df.columns:
        values = df[col_name].dropna()
        if col_name in UNCLEANED_COLUMNS or values.empty:
            continue
        if not values.map(lambda value: isinstance(value, str | list)).all():
            continue
        text = df[col_name].map(
            lambda value: ", ".join(map(str, value)) if isinstance(value, list) else value
        )
        df[col_name] = (
            text.str.strip("[]")
            .str.replace("'", "", regex=False)
            .str.replace(r"(?<=\w)[, ](?=\w)", "_", regex=True)
            .str.lower()
        )
    return df


def group_path_parts(neuron_data: dict[str, Any], group_by: str) -> list[str]:
    """Return the folder names that group a neuron's file by metadata fields.

    `/` and `\\` become `_`. An empty value becomes `unknown`.

    Args:
        neuron_data: Dictionary containing neuron metadata
        group_by: Comma-separated list of fields to group by

    Returns:
        One folder name for each field that the neuron has, in `group_by` order
    """
    parts: list[str] = []
    for field in group_by.split(","):
        field = field.strip()
        if field in neuron_data:
            name = str(neuron_data[field]).replace("/", "_").replace("\\", "_")
            parts.append(name or "unknown")
    return parts
