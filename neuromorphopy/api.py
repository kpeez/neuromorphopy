import asyncio
import hashlib
import random
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from types import TracebackType
from typing import Any, Self

import httpx
import pandas as pd
from tqdm.asyncio import tqdm

from .exceptions import ApiError
from .io.download import (
    MANIFEST_FILENAME,
    DownloadManifest,
    check_swc,
    safe_path,
    swc_url,
    write_atomic,
)
from .utils import (
    NEUROMORPHO_API,
    USER_AGENT,
    clean_metadata_columns,
    get_logger,
    group_path_parts,
    tls_verify,
)

logger = get_logger()

# NeuroMorpho.org is one shared academic server. 4 concurrent requests is the rate of the
# 2026-12-18 audit pull, which ran without errors; the CLI allows at most 16.
DEFAULT_MAX_CONCURRENT = 4

PAGE_SIZE = 500  # the server's maximum page size for neuron records
MAX_ATTEMPTS = 6
RETRY_BASE_DELAY = 1.0  # seconds; attempt n waits a random 0 to base * 2**n, at most the cap
RETRY_MAX_DELAY = 60.0


@dataclass(frozen=True)
class DownloadSummary:
    """Outcome of a download run. `failed` neurons are tried again on the next run."""

    written: int
    skipped: int
    failed: int
    manifest_path: Path


class NeuroMorphoClient:
    def __init__(
        self,
        max_concurrent: int = DEFAULT_MAX_CONCURRENT,
        max_connections: int = 100,
        insecure: bool = False,
    ):
        """Create a client. Use it as an async context manager.

        Args:
            max_concurrent: Maximum concurrent requests
            max_connections: Maximum open connections
            insecure: Use the legacy TLS context, which skips certificate and hostname checks.
                Use it only if NeuroMorpho.org fails default certificate verification.
        """
        self.base_url = NEUROMORPHO_API
        self.max_concurrent = max_concurrent
        # Connection limits
        self.limits = httpx.Limits(
            max_connections=max_connections,
            max_keepalive_connections=max_concurrent,
        )
        self.verify = tls_verify(insecure)
        if insecure:
            logger.warning("TLS certificate verification is off (insecure=True)")
        self.session: httpx.AsyncClient | None = None

    async def __aenter__(self) -> Self:
        self.session = httpx.AsyncClient(
            limits=self.limits,
            verify=self.verify,
            headers={"User-Agent": USER_AGENT},
            timeout=60.0,
            follow_redirects=True,
        )
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc_val: BaseException | None,
        exc_tb: TracebackType | None,
    ) -> None:
        if self.session:
            await self.session.aclose()

    @property
    def client(self) -> httpx.AsyncClient:
        """Get the underlying httpx AsyncClient."""
        if self.session is None:
            raise RuntimeError("Session not initialized. Use 'async with NeuroMorphoClient()'.")
        return self.session

    async def _fetch_page(
        self, query: dict[str, Any], page: int, size: int
    ) -> tuple[list[dict[str, Any]], int]:
        """Fetch one page of search results.

        The server reads multi-field filters only from a JSON body; in the `q` parameter it
        honors only the first field. So filters go in a POST body, and `page`, `size`, and
        `sort` go in the URL.

        Returns:
            The page's neuron records and the server's total match count.
        """
        filters = {field: values for field, values in query.items() if field != "_sort"}
        params: dict[str, Any] = {"page": page, "size": size}
        sort_info = query.get("_sort")
        if sort_info:
            params["sort"] = f"{sort_info['field']},{sort_info['order']}"

        if filters:
            data = await self._request_json(
                "POST", f"{self.base_url}/neuron/select", params=params, json=filters
            )
        else:
            data = await self._request_json("GET", f"{self.base_url}/neuron", params=params)

        try:
            total = int(data["page"]["totalElements"])
        except (KeyError, TypeError, ValueError) as e:
            raise ApiError(f"Unexpected API response format: {str(data)[:200]}") from e
        return data.get("_embedded", {}).get("neuronResources", []), total

    async def _request_json(
        self,
        method: str,
        url: str,
        params: dict[str, Any],
        json: dict[str, Any] | None = None,
    ) -> Any:
        """Send a request and return its JSON body, with retries for transient failures.

        Retries timeouts, connection errors, HTTP 429 and 5xx, and HTTP 200 bodies that are not
        JSON, with exponential backoff and full jitter. Other HTTP errors raise at once.
        """
        error = ""
        for attempt in range(1, MAX_ATTEMPTS + 1):
            try:
                response = await self.client.request(method, url, params=params, json=json)
            except httpx.TransportError as e:
                error = f"{type(e).__name__}: {e}"
            else:
                if response.status_code == 429 or response.status_code >= 500:
                    error = f"HTTP {response.status_code}"
                elif response.is_error:
                    raise ApiError(
                        f"{method} {response.url}: {response.text[:200]}",
                        status_code=response.status_code,
                    )
                else:
                    try:
                        return response.json()
                    except ValueError:
                        error = f"HTTP {response.status_code} with a body that is not JSON"
            if attempt < MAX_ATTEMPTS:
                delay = random.uniform(0, min(RETRY_MAX_DELAY, RETRY_BASE_DELAY * 2**attempt))
                logger.warning(
                    f"{method} {url} attempt {attempt} failed ({error}); retry in {delay:.1f}s"
                )
                await asyncio.sleep(delay)
        raise ApiError(f"{method} {url} failed after {MAX_ATTEMPTS} attempts: {error}")

    async def search_neurons(
        self,
        query: dict[str, Any],
        output_dir: Path | None = None,
        metadata_filename: str = "neuron_metadata.csv",
        show_progress: bool = True,
    ) -> list[dict[str, Any]]:
        """Search for neurons with concurrent pagination and progress bar.

        Uses /neuron if query is empty, /neuron/select otherwise.

        Args:
            query: Search query parameters
            output_dir: Optional directory to save metadata CSV
            metadata_filename: Name of the metadata file
            show_progress: Whether to show progress bar

        Returns:
            List of neuron dictionaries
        """
        sem = asyncio.Semaphore(self.max_concurrent)

        first_page, total = await self._fetch_page(query, page=0, size=PAGE_SIZE)

        if total == 0:
            print("No neurons found matching the criteria.")
            return []

        print(f"Found {total} neurons. Fetching details...")
        pages = (total + PAGE_SIZE - 1) // PAGE_SIZE

        async def fetch_with_sem(page: int) -> list[dict[str, Any]]:
            async with sem:
                neurons, page_total = await self._fetch_page(query, page, PAGE_SIZE)
            if page_total != total:
                raise ApiError(
                    f"The match count changed from {total} to {page_total} during the search"
                )
            return neurons

        tasks = [fetch_with_sem(page) for page in range(1, pages)]
        results: list[list[dict[str, Any]]]
        if show_progress:
            results = await tqdm.gather(*tasks, desc="Fetching neurons", total=pages - 1)
        else:
            results = await asyncio.gather(*tasks)

        neurons = first_page + [neuron for page_results in results for neuron in page_results]
        n_unique = len({neuron["neuron_id"] for neuron in neurons})
        if len(neurons) != total or n_unique != total:
            raise ApiError(
                f"Incomplete search: got {len(neurons)} records with {n_unique} unique "
                f"neuron_id values, expected {total}"
            )

        if output_dir:
            output_dir = Path(output_dir)
            output_dir.mkdir(parents=True, exist_ok=True)
            print("Processing metadata...")
            df = pd.DataFrame(neurons)
            df = clean_metadata_columns(df)

            metadata_path = output_dir / metadata_filename
            df.to_csv(metadata_path, index=False)
            print(f"Saved metadata for {len(neurons)} neurons to {metadata_path}")

        return neurons

    async def _fetch_swc(self, row: dict[str, Any], path: Path) -> None:
        """Download one neuron's SWC file to `path` and record the outcome in its manifest row.

        Retries timeouts, connection errors, HTTP 429 and 5xx, and HTTP 200 bodies that are not
        SWC text. Records HTTP 404 and other client errors without a retry. Other errors raise,
        and the row keeps the attempts made until then.
        """
        name = row["neuron_name"]
        if not row["archive"]:
            row["error"] = "no archive in the neuron metadata, so the file URL is unknown"
            return
        url = row["url"] = swc_url(row["archive"], name)
        for attempt in range(1, MAX_ATTEMPTS + 1):
            row["attempts"] = attempt
            row["utc_fetched"] = datetime.now(UTC).isoformat(timespec="seconds")
            row["http_status"] = None
            try:
                response = await self.client.get(url)
            except httpx.TransportError as e:
                row["error"] = f"{type(e).__name__}: {e}"
            else:
                row["http_status"] = response.status_code
                body = response.content
                if response.status_code == 200:
                    is_swc, data_lines, bad_lines = check_swc(body)
                    if is_swc:
                        write_atomic(path, body)
                        row.update(
                            error=None,
                            bytes=len(body),
                            swc_data_lines=data_lines,
                            swc_bad_lines=bad_lines,
                            sha256=hashlib.sha256(body).hexdigest(),
                            ok=True,
                        )
                        return
                    row["error"] = "HTTP 200 but the body is not SWC text (no SWC data line)"
                elif response.status_code == 429 or response.status_code >= 500:
                    row["error"] = f"HTTP {response.status_code}"
                else:
                    row["error"] = f"HTTP {response.status_code}"
                    return
            if attempt < MAX_ATTEMPTS:
                delay = random.uniform(0, min(RETRY_MAX_DELAY, RETRY_BASE_DELAY * 2**attempt))
                logger.warning(
                    f"{name}: attempt {attempt} failed ({row['error']}); retry in {delay:.1f}s"
                )
                await asyncio.sleep(delay)

    async def download_neurons(
        self,
        neurons: list[dict[str, Any]],
        output_dir: Path,
        max_concurrent: int | None = None,
        show_progress: bool = True,
        group_by: str | None = None,
    ) -> DownloadSummary:
        """Download the standardized SWC file of each neuron.

        Each neuron needs `neuron_name` and `archive`, as `search_neurons` returns them. Files go
        to `output_dir/downloads/<neuron_name>.swc` with the server's exact bytes. Each outcome
        goes to `output_dir/download_manifest.csv`. A later run skips a neuron only when its
        manifest row is a success and the file on disk still has the recorded sha256; it tries
        every other neuron again.

        Args:
            neurons: List of neuron dictionaries from search_neurons
            output_dir: Base directory for downloads
            max_concurrent: Override default concurrent downloads
            show_progress: Whether to show progress bar
            group_by: Optional comma-separated list of fields to group downloads by

        Returns:
            The counts of files written, skipped as already verified, and failed.
        """
        output_dir = Path(output_dir)
        downloads_dir = output_dir / "downloads"
        downloads_dir.mkdir(parents=True, exist_ok=True)
        manifest = DownloadManifest(output_dir / MANIFEST_FILENAME)
        download_semaphore = asyncio.Semaphore(max_concurrent or self.max_concurrent)
        counts = {"written": 0, "skipped": 0, "failed": 0}

        async def download_one(neuron: dict[str, Any]) -> None:
            name = neuron["neuron_name"]
            row: dict[str, Any] = {
                "neuron_id": neuron.get("neuron_id"),
                "neuron_name": name,
                "archive": neuron.get("archive"),
                "attempts": 0,
                "ok": False,
            }
            try:
                groups = group_path_parts(neuron, group_by) if group_by else []
                path = safe_path(downloads_dir, *groups, f"{name}.swc")
            except ValueError as e:
                row["error"] = f"not written: {e}"
            else:
                row["path"] = path.relative_to(output_dir).as_posix()
                # One neuron's error (a bad body, a full disk) must not end the run and lose the
                # other rows. Exception excludes KeyboardInterrupt and CancelledError.
                try:
                    if manifest.is_verified(name, path, row["path"]):
                        counts["skipped"] += 1
                        return
                    async with download_semaphore:
                        await self._fetch_swc(row, path)
                except Exception as e:  # noqa: BLE001
                    row.update(ok=False, error=f"{type(e).__name__}: {e}")
            manifest.append(row)
            if row["ok"]:
                counts["written"] += 1
                logger.debug(f"Downloaded {name} to {row['path']}")
            else:
                counts["failed"] += 1
                logger.error(f"Failed to download {name}: {row['error']}")

        tasks = [download_one(n) for n in neurons]
        try:
            if show_progress:
                await tqdm.gather(*tasks, desc="Downloading neurons")
            else:
                await asyncio.gather(*tasks)
        finally:
            manifest.save()
        return DownloadSummary(**counts, manifest_path=manifest.path)


def search_and_download(
    query: dict[str, Any],
    output_dir: Path,
    metadata_filename: str = "neuron_metadata.csv",
    max_concurrent: int = DEFAULT_MAX_CONCURRENT,
    group_by: str | None = None,
    insecure: bool = False,
) -> DownloadSummary:
    """Search for neurons, save their metadata, and download their SWC files.

    Args:
        query: Search query parameters
        output_dir: Base directory for all data
        metadata_filename: Name of the metadata file
        max_concurrent: Maximum concurrent operations
        group_by: Optional comma-separated list of fields to group downloads by
        insecure: Use the legacy TLS context with no certificate checks

    Returns:
        The counts of files written, skipped as already verified, and failed.
    """
    output_dir = Path(output_dir)

    async def _run() -> DownloadSummary:
        async with NeuroMorphoClient(max_concurrent=max_concurrent, insecure=insecure) as client:
            neurons = await client.search_neurons(
                query=query, output_dir=output_dir, metadata_filename=metadata_filename
            )
            return await client.download_neurons(
                neurons, output_dir, max_concurrent=max_concurrent, group_by=group_by
            )

    summary = asyncio.run(_run())
    print(
        f"Wrote {summary.written} files to {output_dir / 'downloads'}, skipped "
        f"{summary.skipped} already verified, failed {summary.failed}. "
        f"Manifest: {summary.manifest_path}"
    )
    return summary
