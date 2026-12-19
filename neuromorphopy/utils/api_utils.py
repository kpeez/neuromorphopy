"""Utility functions for the NeuroMorpho.org API.

TLS:
    Requests verify the server certificate by default. NeuroMorpho.org passed default
    certificate verification on 2026-12-18. Earlier, its server needed a legacy context with
    no certificate or hostname checks and weak DH keys (`DEFAULT:@SECLEVEL=1`). That context
    stays available as an opt-in fallback. Every request path takes `insecure` explicitly:
    `NeuroMorphoClient(insecure=True)`, `search_and_download(..., insecure=True)`,
    `Query.from_file(..., insecure=True)`, `QueryFields.get_values(..., insecure=True)`, and the
    CLI `--insecure` flag. No setting outlives the call that receives it.
"""

import hashlib
import math
import re
import ssl
from importlib.metadata import version
from typing import Any

import httpx
import pandas as pd

NEUROMORPHO = "https://neuromorpho.org"
NEUROMORPHO_API = "https://neuromorpho.org/api"
USER_AGENT = f"neuromorphopy/{version('neuromorphopy')}"
NEURON_INFO = f"{NEUROMORPHO}/neuron_info.jsp?neuron_name="


def get_neuromorpho_ssl_context() -> ssl.SSLContext:
    """Create an SSL context compatible with NeuroMorpho's legacy security settings."""
    context = ssl.create_default_context()
    context.check_hostname = False
    context.verify_mode = ssl.CERT_NONE
    # Allow weak DH keys (SECLEVEL=1)
    context.set_ciphers("DEFAULT:@SECLEVEL=1")
    return context


def tls_verify(insecure: bool) -> ssl.SSLContext | bool:
    """Return the httpx `verify` value: default verification, or the legacy context."""
    return get_neuromorpho_ssl_context() if insecure else True


def request_url_get(url: str, *, insecure: bool = False, **kwargs: Any) -> httpx.Response:
    """Send a GET request with a short-lived client, for the synchronous field lookups.

    Args:
        url: The URL to get
        insecure: Use the legacy TLS context, which skips certificate and hostname checks
        **kwargs: Passed to `httpx.Client.get`
    """
    with httpx.Client(
        verify=tls_verify(insecure),
        headers={"User-Agent": USER_AGENT},
        timeout=60.0,
        follow_redirects=True,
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


def _is_text(value: Any) -> bool:
    """Whether a value is a string or a list of strings."""
    if isinstance(value, list):
        return all(isinstance(item, str) for item in value)
    return isinstance(value, str)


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
        if not values.map(_is_text).all():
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


_UNSAFE_FILENAME_CHARS = re.compile(r'[<>:"/\\|?*\x00-\x1f]')
# File systems cap a name at 255 bytes; this leaves room and keeps paths short.
MAX_FOLDER_NAME_BYTES = 200
_HASH_CHARS = 12


def _is_missing(value: Any) -> bool:
    """Whether a metadata value is absent: None, NA, NaN, an empty string, or an empty list."""
    if value is None or value is pd.NA:
        return True
    if isinstance(value, float):
        return math.isnan(value)
    return isinstance(value, str | list) and len(value) == 0


def _cap_folder_name(name: str, full_value: str) -> str:
    """Shorten a folder name to `MAX_FOLDER_NAME_BYTES` of UTF-8.

    A long name keeps its start, cut on a character boundary, and ends with `-` and a hash of
    the full value, so two long values that share a start still get different folders.
    """
    encoded = name.encode("utf-8")
    if len(encoded) <= MAX_FOLDER_NAME_BYTES:
        return name
    digest = hashlib.sha256(full_value.encode("utf-8")).hexdigest()[:_HASH_CHARS]
    head = encoded[: MAX_FOLDER_NAME_BYTES - _HASH_CHARS - 1].decode("utf-8", errors="ignore")
    return f"{head.rstrip()}-{digest}"


def group_path_parts(neuron_data: dict[str, Any], group_by: str) -> list[str]:
    """Return the folder names that group a neuron's file by metadata fields.

    A list value becomes its items joined with ", " (for example `neocortex, layer 5`).
    Characters that a file system may reject become `_`. A missing value (None, NA, NaN, an
    empty string, or an empty list) becomes `unknown`; 0 and False are kept. A name longer
    than `MAX_FOLDER_NAME_BYTES` is shortened and ends with a hash of the full value.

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
            value = neuron_data[field]
            if _is_missing(value):
                parts.append("unknown")
                continue
            text = ", ".join(map(str, value)) if isinstance(value, list) else str(value)
            name = _UNSAFE_FILENAME_CHARS.sub("_", text).strip() or "unknown"
            parts.append(_cap_folder_name(name, text))
    return parts
