from __future__ import annotations

import json
import subprocess
from pathlib import Path

import httpx

from audit.radar import run_radar
from audit.repo_health import ROOT


def test_governed_radar_uses_etag_and_never_fetches_code(tmp_path: Path) -> None:
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    (tmp_path / "config").mkdir()
    (tmp_path / "docs").mkdir()
    (tmp_path / "docs/ACCEPTANCE_CRITERIA_LIVE_PROMOTION.md").write_text(
        "### AC-06 — present\n**Stato:** APERTO.\n"
    )
    (tmp_path / "config/radar_watchlist.yaml").write_text(
        (ROOT / "config/radar_watchlist.yaml").read_text()
    )
    phase = 1
    calls: list[str] = []
    hits: list[str] = []
    cache: dict = {}

    def github(request: httpx.Request) -> httpx.Response:
        assert request.method == "GET" and request.url.host == "api.github.com"
        p = request.url.path
        calls.append(p)
        assert all(s not in p for s in ("/contents/", "/compare/", "/git/blobs/", "/archive/"))
        etag = f'"{phase}-{p}"'
        if request.headers.get("If-None-Match") == etag:
            hits.append(p)
            return httpx.Response(304)
        if p.endswith("/releases/latest"):
            if "awesome" in p:
                return httpx.Response(404)
            return httpx.Response(
                200,
                headers={"ETag": etag},
                json={"tag_name": f"v{phase}", "body": "not retained", "assets": ["not retained"]},
            )
        if p.endswith("/tags"):
            return httpx.Response(200, headers={"ETag": etag}, json=[{"name": f"v{phase}"}])
        if "/git/ref/tags/" in p:
            return httpx.Response(
                200, headers={"ETag": etag}, json={"object": {"type": "tag", "sha": "c" * 40}}
            )
        if "/git/tags/" in p:
            return httpx.Response(
                200,
                headers={"ETag": etag},
                json={"object": {"type": "commit", "sha": str(phase) * 40}},
            )
        if "/git/commits/" in p:
            return httpx.Response(
                200, headers={"ETag": etag}, json={"tree": {"sha": str(phase) * 40}}
            )
        assert "/git/trees/" in p and request.url.params.get("recursive") == "1"
        return httpx.Response(
            200,
            headers={"ETag": etag},
            json={
                "truncated": False,
                "tree": [
                    {"path": f"folder{phase}", "type": "tree"},
                    {"path": "pyproject.toml", "type": "blob", "sha": str(phase) * 40},
                    {"path": "source.py", "type": "blob", "sha": "0" * 40},
                ],
            },
        )

    with httpx.Client(transport=httpx.MockTransport(github), trust_env=False) as client:
        initial, failed = run_radar(tmp_path, client, cache)
        assert not failed and len(initial["cards"]) == 5
        assert all(card["category"] == "NO_ACTION" for card in initial["cards"])
        _, failed = run_radar(tmp_path, client, cache)
        assert not failed and len(hits) >= 15 and len(calls) > len(hits)
        phase = 2
        final, failed = run_radar(tmp_path, client, cache)
    assert not failed
    assert [card["category"] for card in final["cards"]] == [
        "REFERENCE",
        "REFERENCE",
        "NO_ACTION",
        "NO_ACTION",
        "NO_ACTION",
    ]
    delta = final["structural_deltas"]["HKUDS/Vibe-Trading"]
    assert delta["folders_added"] == ["folder2"] and delta["folders_removed"] == ["folder1"]
    assert delta["manifests_changed"] == ["pyproject.toml"]
    serialized = json.dumps(cache)
    assert "not retained" not in serialized and "source.py" not in serialized


def test_metadata_outage_is_unknown_not_empty(tmp_path: Path) -> None:
    (tmp_path / "config").mkdir()
    (tmp_path / "config/radar_watchlist.yaml").write_bytes(
        (ROOT / "config/radar_watchlist.yaml").read_bytes()
    )
    with httpx.Client(
        transport=httpx.MockTransport(lambda _request: httpx.Response(429))
    ) as client:
        result, failed = run_radar(tmp_path, client, {})
    assert failed and result["status"] == "DEGRADED"
    assert all(card["ref"] is None and card["category"] == "NO_ACTION" for card in result["cards"])
    assert all(delta is None for delta in result["structural_deltas"].values())


def test_empty_tag_population_does_not_become_an_estimate(tmp_path: Path) -> None:
    (tmp_path / "config").mkdir()
    watch = tmp_path / "config/radar_watchlist.yaml"
    watch.write_bytes((ROOT / "config/radar_watchlist.yaml").read_bytes())

    def github(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/releases/latest"):
            return httpx.Response(404)
        assert request.url.path.endswith("/tags")
        return httpx.Response(200, json=[])

    with httpx.Client(transport=httpx.MockTransport(github)) as client:
        result, failed = run_radar(tmp_path, client, {})
    assert not failed
    assert all(
        card["category"] == "NO_ACTION" and card["estimated_loc"] is None
        for card in result["cards"]
    )
