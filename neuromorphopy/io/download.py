"""Direct SWC file URLs, SWC body checks, atomic writes, and the resumable download manifest."""

import csv
import hashlib
import os
import re
import urllib.parse
from pathlib import Path, PureWindowsPath
from typing import Any

from neuromorphopy.utils import NEUROMORPHO

MANIFEST_FILENAME = "download_manifest.csv"
MANIFEST_FIELDS = (
    "neuron_id",
    "neuron_name",
    "archive",
    "url",
    "path",
    "http_status",
    "attempts",
    "utc_fetched",
    "error",
    "bytes",
    "swc_data_lines",
    "swc_bad_lines",
    "sha256",
    "ok",
)
_NUMBER = re.compile(rb"^[+-]?(\d+(\.\d*)?|\.\d+)([eE][+-]?\d+)?$")
_HTML_STARTS = (b"<!doctype", b"<html", b"<?xml", b"<head", b"<body")


def swc_url(archive: str, neuron_name: str) -> str:
    """Return the URL of a neuron's standardized (CNG) SWC file.

    The rule is `dableFiles/<lowercase archive>/CNG version/<neuron name>.CNG.swc`, with both
    names URL-quoted. It matched the scraped download link for every cell checked against
    NeuroMorpho.org on 2026-12-18.
    """
    archive_part = urllib.parse.quote(archive.lower(), safe="")
    name_part = urllib.parse.quote(neuron_name, safe="")
    return f"{NEUROMORPHO}/dableFiles/{archive_part}/CNG%20version/{name_part}.CNG.swc"


def check_swc(body: bytes) -> tuple[bool, int, int]:
    """Check that a response body is SWC text.

    Returns:
        Whether the body looks like SWC, its count of data lines, and the count of data lines
        that do not start with 7 numbers. A body is SWC only if it is not HTML and at least one
        data line starts with 7 numbers.
    """
    head = body[:512].lstrip().lower()
    if not body.strip() or head.startswith(_HTML_STARTS) or b"<html" in head:
        return False, 0, 0
    data_lines = bad_lines = 0
    for line in body.splitlines():
        line = line.strip()
        if not line or line.startswith(b"#"):
            continue
        data_lines += 1
        fields = line.split()
        if len(fields) < 7 or not all(_NUMBER.match(field) for field in fields[:7]):
            bad_lines += 1
    return data_lines > bad_lines, data_lines, bad_lines


def safe_path(base_dir: Path, *parts: str) -> Path:
    """Join path parts under `base_dir`, or raise ValueError if the result could leave it.

    Each part comes from server metadata (a neuron name or a `--group-by` value), so each must
    be one plain path component: not empty, `.` or `..`, and with no `/`, `\\`, NUL, or drive.
    """
    for part in parts:
        if (
            part in ("", ".", "..")
            or any(char in part for char in "/\\\0")
            or PureWindowsPath(part).drive
        ):
            raise ValueError(f"unsafe path component {part!r}")
    path = base_dir.joinpath(*parts)
    if not path.resolve().is_relative_to(base_dir.resolve()):
        raise ValueError(f"path {path} is outside {base_dir}")
    return path


def write_atomic(path: Path, data: bytes) -> None:
    """Write bytes through a temporary file, so the path holds either nothing or all of them."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f"{path.name}.tmp-{os.getpid()}")
    try:
        with tmp.open("wb") as fh:
            fh.write(data)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, path)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _is_complete_row(row: dict[Any, Any]) -> bool:
    """Whether a row read by `csv.DictReader` has exactly the manifest fields and an `ok` flag.

    `DictReader` sets missing fields to None and puts extra fields under the key None.
    """
    return (
        list(row) == list(MANIFEST_FIELDS)
        and None not in row.values()
        and bool(row["neuron_name"])
        and row["ok"] in ("True", "False")
    )


class DownloadManifest:
    """One row per neuron with the outcome of its latest download attempt.

    Rows are appended as downloads finish, so an interrupted run keeps its progress. The last
    row for a neuron wins. Loading drops rows that do not match the schema, such as a line cut
    short when a run was killed. `save()` rewrites the file with one row per neuron.
    """

    def __init__(self, path: Path):
        self.path = path
        self.rows: dict[str, dict[str, str]] = {}
        if path.exists():
            with path.open(newline="", encoding="utf-8") as fh:
                for row in csv.DictReader(fh):
                    if _is_complete_row(row):
                        self.rows[row["neuron_name"]] = row
        self.save()

    def is_verified(self, neuron_name: str, path: Path, relative_path: str) -> bool:
        """Whether the neuron's file was written by a successful download and is unchanged."""
        row = self.rows.get(neuron_name)
        return (
            row is not None
            and row.get("ok") == "True"
            and row.get("path") == relative_path
            and path.is_file()
            and sha256_file(path) == row.get("sha256")
        )

    def append(self, row: dict[str, Any]) -> None:
        text_row = {
            field: "" if row.get(field) is None else str(row[field]) for field in MANIFEST_FIELDS
        }
        self.rows[text_row["neuron_name"]] = text_row
        with self.path.open("a", newline="", encoding="utf-8") as fh:
            csv.DictWriter(fh, fieldnames=MANIFEST_FIELDS).writerow(text_row)

    def save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_name(f"{self.path.name}.tmp-{os.getpid()}")
        with tmp.open("w", newline="", encoding="utf-8") as fh:
            writer = csv.DictWriter(fh, fieldnames=MANIFEST_FIELDS, extrasaction="ignore")
            writer.writeheader()
            writer.writerows(self.rows.values())
        os.replace(tmp, self.path)
