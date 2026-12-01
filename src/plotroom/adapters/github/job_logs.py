"""Read one Actions job's log text so the orchestrator can read it through the server."""

from typing import Any

import httpx

from plotroom.adapters.github.junit import _download_url, download_tail  # pyright: ignore[reportPrivateUsage]
from plotroom.adapters.github.read import GitHubReadClient
from plotroom.core.main_red import MAX_LOG_CHARS

MAX_LOG_DOWNLOAD = 64 * 1024 * 1024
# GitHub serves job logs from its results receiver, Azure blob storage or a pipelines host.
LOG_HOSTS = r"pipelines[a-z0-9]*\.actions\.githubusercontent\.com"


async def fetch_job_log(
    api: GitHubReadClient, client: httpx.AsyncClient, token: str, job: int
) -> dict[str, Any]:
    """The last ``MAX_LOG_CHARS`` of the job's log, whole lines, with the full size."""
    location = await api.job_log_location(client, token, job)
    url = _download_url(location, api.api_url, extra_hosts=LOG_HOSTS)
    tail, total = await download_tail(url, MAX_LOG_CHARS, MAX_LOG_DOWNLOAD)
    text = tail.decode("utf-8", errors="replace")
    truncated = total > len(tail)
    if truncated and "\n" in text:
        text = text.split("\n", 1)[1]  # drop the line the cut went through
    return {"job": job, "text": text, "truncated": truncated, "bytes": total}
