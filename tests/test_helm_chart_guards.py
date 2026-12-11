"""The chart keeps one bad project from taking the others down, and renders only lists the server accepts."""

import json
import shutil
import subprocess
from pathlib import Path
from typing import Any, cast

import httpx
import pytest
import yaml

from plotroom.adapters.mcp import build_app
from plotroom.app.config import ConfigError, load_config
from plotroom.core.ledger import Ledger
from test_helm_project_secrets import pod, render, resources

HELM = shutil.which("helm")
CHART = Path(__file__).resolve().parents[1] / "deploy" / "helm"
pytestmark = pytest.mark.skipif(HELM is None, reason="Helm is required to render the chart")


async def _refuse(_token: str) -> None:
    return None


async def test_one_unavailable_project_does_not_fail_the_charts_readiness_probe(
    tmp_path: Path,
) -> None:
    rendered = resources(render(tmp_path, {"projects": ["alpha", "beta"]}))
    probe = pod(rendered["Deployment"])["containers"][0]["readinessProbe"]["httpGet"]
    host = {header["name"]: header["value"] for header in probe["httpHeaders"]}["Host"]
    # "beta" failed to open (a corrupt file, say); "alpha" serves normally.
    ledgers = cast("dict[str, Ledger]", {"alpha": object()})
    app = build_app(("alpha", "beta"), [host], ledgers=ledgers, authenticate=cast("Any", _refuse))
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url=f"http://{host}") as http:
        assert (await http.get("/readyz/alpha")).status_code == 200
        assert (await http.get("/readyz/beta")).status_code == 503
        response = await http.get(probe["path"])
    assert response.status_code == 200, (
        f"the chart probes {probe['path']}, which takes the only Service backend out of "
        "rotation while alpha still serves"
    )


def _render_config(tmp_path: Path, projects: list[str] | None) -> subprocess.CompletedProcess[str]:
    assert HELM is not None
    values_file = tmp_path / "values.json"
    values_file.write_text(json.dumps({"projects": projects}), encoding="utf-8")
    return subprocess.run(
        [HELM, "template", "fixture", str(CHART), "-f", str(values_file)],
        capture_output=True,
        text=True,
        check=False,
        timeout=20,
    )


@pytest.mark.parametrize(
    "projects",
    [["fixture", "fixture"], [], ["Fixture"], None],
    ids=["duplicate", "empty", "uppercase", "null"],
)
def test_the_chart_never_renders_a_project_list_the_server_refuses(
    tmp_path: Path, projects: list[str] | None
) -> None:
    result = _render_config(tmp_path, projects)
    if result.returncode != 0:
        # Refusing at render time is acceptable, as long as it is about the project list.
        assert "projects" in result.stderr, result.stderr
        return
    documents = cast("list[dict[str, Any]]", list(yaml.safe_load_all(result.stdout)))
    [config_map] = [doc for doc in documents if doc["kind"] == "ConfigMap"]
    rendered = tmp_path / "plotroom.toml"
    rendered.write_text(config_map["data"]["plotroom.toml"], encoding="utf-8")
    try:
        load_config(rendered, {})
    except ConfigError as exc:
        pytest.fail(f"helm rendered projects={projects!r}, which the server refuses: {exc}")
