import asyncio
import random
from pathlib import Path
from types import TracebackType
from typing import Any, Self

import httpx
import pandas as pd
from tqdm.asyncio import tqdm

from .exceptions import ApiError
from .io.swc import get_swc_url
from .utils import (
    NEUROMORPHO_API,
    clean_metadata_columns,
    generate_grouped_path,
    get_logger,
    get_neuromorpho_ssl_context,
)

logger = get_logger()

PAGE_SIZE = 500  # the server's maximum page size for neuron records
MAX_ATTEMPTS = 6
RETRY_BASE_DELAY = 1.0  # seconds; attempt n waits a random 0 to base * 2**n, at most the cap
RETRY_MAX_DELAY = 60.0


class NeuroMorphoClient:
    def __init__(
        self,
        max_concurrent: int = 20,
        max_connections: int = 100,
    ):
        self.base_url = NEUROMORPHO_API
        self.max_concurrent = max_concurrent
        # Connection limits
        self.limits = httpx.Limits(
            max_connections=max_connections,
            max_keepalive_connections=max_concurrent,
        )
        self.ssl_context = get_neuromorpho_ssl_context()
        self.session: httpx.AsyncClient | None = None

    async def __aenter__(self) -> Self:
        self.session = httpx.AsyncClient(
            limits=self.limits,
            verify=self.ssl_context,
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

    @staticmethod
    async def get_swc_url(neuron_name: str) -> str:
        """Get the SWC file URL for a neuron."""
        # run the synchronous function in a thread pool to avoid blocking the event loop
        loop = asyncio.get_event_loop()
        return await loop.run_in_executor(None, get_swc_url, neuron_name)

    async def download_neurons(
        self,
        neurons: list[dict[str, Any]],
        output_dir: Path,
        max_concurrent: int | None = None,
        show_progress: bool = True,
        group_by: str | None = None,
    ) -> None:
        """Download SWC files for multiple neurons.

        Args:
            neurons: List of neuron dictionaries from search_neurons
            output_dir: Base directory for downloads
            max_concurrent: Override default concurrent downloads
            show_progress: Whether to show progress bar
            group_by: Optional comma-separated list of fields to group downloads by
        """
        output_dir = Path(output_dir)
        downloads_dir = output_dir / "downloads"
        downloads_dir.mkdir(parents=True, exist_ok=True)

        download_semaphore = asyncio.Semaphore(max_concurrent or self.max_concurrent)

        async def download_one(neuron: dict[str, Any]) -> None:
            async with download_semaphore:
                name = neuron["neuron_name"]

                # generate target path based on grouping
                if group_by:
                    target_dir = generate_grouped_path(downloads_dir, neuron, group_by)
                    target_dir.mkdir(parents=True, exist_ok=True)
                    output_path = target_dir / f"{name}.swc"
                else:
                    output_path = downloads_dir / f"{name}.swc"

                # skip if already downloaded
                if output_path.exists():
                    logger.debug(f"Skipping {name}: already downloaded")
                    return

                try:
                    # use the shared session from the client
                    url = await self.get_swc_url(name)
                    response = await self.client.get(url)
                    response.raise_for_status()
                    content = response.text
                    output_path.write_text(content)
                    logger.info(f"Downloaded {name} to {output_path}")
                except Exception as e:  # noqa: BLE001 - per-neuron download must not abort batch
                    logger.error(f"Error downloading {name}: {e}")

        tasks = [download_one(n) for n in neurons]
        if show_progress:
            await tqdm.gather(*tasks, desc="Downloading neurons")
        else:
            await asyncio.gather(*tasks)


def search_and_download(
    query: dict[str, Any],
    output_dir: Path,
    metadata_filename: str = "neuron_metadata.csv",
    max_concurrent: int = 20,
    group_by: str | None = None,
) -> int:
    """Convenience function for synchronous usage.

    Args:
        query: Search query parameters
        output_dir: Base directory for all data
        metadata_filename: Name of the metadata file
        max_concurrent: Maximum concurrent operations
        group_by: Optional comma-separated list of fields to group downloads by
    """

    async def _run() -> int:
        async with NeuroMorphoClient(max_concurrent=max_concurrent) as client:
            # search and save metadata to base directory
            neurons = await client.search_neurons(
                query=query, output_dir=output_dir, metadata_filename=metadata_filename
            )

            # if group_by is specified, modify the output directory structure
            if group_by:
                downloads_dir = output_dir / "downloads"
                for neuron in neurons:
                    target_dir = generate_grouped_path(downloads_dir, neuron, group_by)
                    target_dir.mkdir(parents=True, exist_ok=True)

            await client.download_neurons(
                neurons, output_dir, max_concurrent=max_concurrent, group_by=group_by
            )

            return len(neurons)

    # capture the count returned by _run
    count = asyncio.run(_run())
    print(f"Downloaded {count} neurons to {output_dir}/downloads")

    return count
