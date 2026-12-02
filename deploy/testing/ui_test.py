"""Replace only the public branch-trial API candidate and web containers.

This runner is installed by the UI trial workflow. Resolved Compose models remain
root-only on the host; no production schema or ingestion service is changed.
"""

from __future__ import annotations

import argparse
import copy
import fcntl
import json
import os
import re
import shutil
import time
import urllib.error
import urllib.request
from pathlib import Path

import ingestion_test as test

SERVICES = {"api-candidate": "api", "web": "web"}
# Services from the api image that the trial also moves when the live model has them
# (the MCP server runs only once its compose profile is enabled; see components/api).
OPTIONAL_SERVICES = {"mcp": "api"}
IMAGE_RE = re.compile(r"ghcr\.io/arjundoshi221/factorlab-(api|web)@sha256:[0-9a-f]{64}\Z")
COMMIT_RE = re.compile(r"[0-9a-f]{40}\Z")
TRIAL_RE = re.compile(r"ui-[0-9a-f]{12}\Z")


def trial_services(model: dict) -> dict[str, str]:
    """The services this trial replaces: the UI pair plus optional ones the model defines."""

    present = {k: v for k, v in OPTIONAL_SERVICES.items() if k in model.get("services", {})}
    return {**SERVICES, **present}


def candidate_model(live: dict, image_ids: dict[str, str]) -> dict:
    missing = SERVICES.keys() - live["services"].keys()
    if missing:
        raise RuntimeError(f"Trial services are missing: {', '.join(sorted(missing))}")
    services = trial_services(live)
    candidate = copy.deepcopy(live)
    for service, image_id in image_ids.items():
        if service not in services or not re.fullmatch(r"sha256:[0-9a-f]{64}", image_id):
            raise RuntimeError(f"Invalid candidate image for {service}")
        candidate["services"][service]["image"] = image_id
    if set(image_ids) != set(services):
        raise RuntimeError("Every trial service needs a candidate image")
    return candidate


def running_names() -> list[str]:
    return test.run(
        "docker",
        "ps",
        "--filter",
        "label=com.docker.compose.project=factorlab",
        "--format",
        "{{.Names}}",
    ).splitlines()


def protected_names(services: dict[str, str] = SERVICES) -> list[str]:
    changed = {f"factorlab-{service}-1" for service in services}
    names = sorted(set(running_names()) - changed)
    if not {"factorlab-api-1", "factorlab-clickhouse"}.issubset(names):
        raise RuntimeError("Primary API or ClickHouse is not running")
    return names


def image_id(image: str, unit: str, commit: str, version: str) -> str:
    match = IMAGE_RE.fullmatch(image)
    if match is None or match.group(1) != unit:
        raise RuntimeError(f"Invalid {unit} image reference")
    test.run("docker", "pull", image)
    [metadata] = json.loads(test.run("docker", "image", "inspect", image))
    labels = metadata["Config"].get("Labels") or {}
    if (
        labels.get("io.factorlab.component") != unit
        or labels.get("org.opencontainers.image.revision") != commit
        or labels.get("org.opencontainers.image.version") != version
    ):
        raise RuntimeError(f"{unit} image labels do not match the trial commit")
    if metadata["Config"].get("User", "").split(":")[0] != ("101" if unit == "web" else "10001"):
        raise RuntimeError(f"Wrong runtime user in {unit} image")
    return metadata["Id"]


def wait_healthy(service: str) -> None:
    deadline = time.monotonic() + 180
    name = f"factorlab-{service}-1"
    while time.monotonic() < deadline:
        [container] = test.inspect([name])
        if not container["State"]["Running"] or container["RestartCount"]:
            raise RuntimeError(f"Unstable service: {service}")
        if container["State"].get("Health", {}).get("Status") == "healthy":
            return
        time.sleep(3)
    raise RuntimeError(f"Health timeout: {service}")


def read_json(url: str) -> dict:
    with urllib.request.urlopen(url, timeout=60) as response:
        if response.status != 200:
            raise RuntimeError(f"HTTP check failed: {url}")
        return json.load(response)


def verify_instruments() -> None:
    base = "http://127.0.0.1:18000/hub/api/v1/market-data/instruments"
    inventory = read_json(base + "?search=AAPL&instrument_type=common&country=US&limit=1")
    if not inventory.get("items") or not isinstance(inventory.get("total"), int):
        raise RuntimeError("Instrument inventory did not resolve the known AAPL listing")
    item = inventory["items"][0]
    identity_url = f"{base}/{item['kind']}/{item['id']}"
    identity = read_json(identity_url)
    if identity.get("instrument", {}).get("id") != item["id"] or not identity.get("datasets"):
        raise RuntimeError("Invalid instrument identity or dataset registry")
    states = {}
    for dataset in (
        "market.bars",
        "market.quotes",
        "alt.political_trades",
        "alt.political_filings",
        "alt.social_reddit_posts",
        "fundamentals.filings",
        "broker.executions",
        "derived.factors",
        "ref.identifier_aliases",
        "meta.expected_series",
    ):
        result = read_json(f"{identity_url}/datasets/{dataset}/coverage")
        state = result.get("state")
        if state not in {"stored", "empty", "missing_table"}:
            raise RuntimeError(f"Instrument coverage failed: {dataset}: {state}")
        if dataset == "market.bars" and state == "missing_table":
            raise RuntimeError("Canonical market bar storage is missing")
        states[dataset] = state
    preview = read_json(f"{identity_url}/datasets/market.bars/rows?limit=2")
    if preview.get("state") not in {"stored", "empty"} or not isinstance(preview.get("rows"), list):
        raise RuntimeError("Instrument record preview failed")
    print("Instrument explorer verified: " + json.dumps(states), flush=True)


def verify_mcp() -> None:
    """The MCP service is up and refuses requests without a Cloudflare Access assertion."""

    with urllib.request.urlopen("http://127.0.0.1:8300/health", timeout=30) as response:
        if response.status != 200:
            raise RuntimeError("MCP health check failed")
    request = urllib.request.Request(
        "http://127.0.0.1:8300/mcp",
        data=b'{"jsonrpc":"2.0","id":1,"method":"tools/list"}',
        headers={"content-type": "application/json", "accept": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            status = response.status
    except urllib.error.HTTPError as exc:
        status = exc.code
    if status != 401:
        raise RuntimeError(f"MCP answered an unauthenticated request with {status}, not 401")


def verify(root: Path) -> None:
    candidate = json.loads((root / "candidate.json").read_text())
    for service in trial_services(candidate):
        wait_healthy(service)
        [container] = test.inspect([f"factorlab-{service}-1"])
        if container["Image"] != candidate["services"][service]["image"]:
            raise RuntimeError(f"Wrong image running: {service}")
    protected = json.loads((root / "protected.json").read_text())
    if test.public_state([row["name"].lstrip("/") for row in protected]) != protected:
        raise RuntimeError("A protected production container changed")
    version = read_json("http://127.0.0.1:8080/version.json")
    if version.get("commit") != (root / "commit").read_text().strip():
        raise RuntimeError("Web commit does not match the trial")
    for path in ("/health", "/hub/api/v1/overview"):
        with urllib.request.urlopen(f"http://127.0.0.1:18000{path}", timeout=30) as response:
            if response.status != 200:
                raise RuntimeError(f"API check failed: {path}")
    indexes = read_json("http://127.0.0.1:18000/hub/api/v1/us/indexes")
    if not isinstance(indexes.get("constructed"), list) or not indexes["constructed"]:
        raise RuntimeError("Invalid US index overview")
    sectors = read_json("http://127.0.0.1:18000/hub/api/v1/us/sectors/performance?weighting=cw")
    if not isinstance(sectors.get("sectors"), list) or not sectors["sectors"]:
        raise RuntimeError("Invalid US sector performance")
    for market in ("US", "IN"):
        for stream in ("daily", "historical"):
            result = read_json(
                "http://127.0.0.1:18000/hub/api/v1/market-data/universe"
                f"?market={market}&stream={stream}&limit=1"
            )
            if not isinstance(result.get("configured_total"), int) or not isinstance(
                result.get("items"), list
            ):
                raise RuntimeError(f"Invalid universe response: {market}/{stream}")
    with urllib.request.urlopen("http://127.0.0.1:8080/market-data", timeout=30) as response:
        if response.status != 200:
            raise RuntimeError("Market Data page is unavailable")
    for path, field in (
        ("services", "services"),
        ("daily", "days"),
        ("coverage", "feeds"),
        ("errors", "issues"),
    ):
        result = read_json(f"http://127.0.0.1:18000/hub/api/v1/monitoring/{path}")
        if not isinstance(result.get(field), list):
            raise RuntimeError(f"Invalid monitoring response: {path}")
        if path == "errors" and result.get("unavailable"):
            raise RuntimeError("Monitoring error history is incomplete")
    with urllib.request.urlopen("http://127.0.0.1:8080/monitoring", timeout=30) as response:
        page = response.read().decode()
    assets = re.findall(r'src="(/assets/[^"<>]+\.js)"', page)
    if not assets:
        raise RuntimeError("Monitoring JavaScript bundle is missing")
    with urllib.request.urlopen(f"http://127.0.0.1:8080{assets[0]}", timeout=30) as response:
        bundle = response.read().decode()
    if "Error inbox" not in bundle or "/monitoring/errors?" not in bundle:
        raise RuntimeError("The served bundle does not contain the new monitoring view")
    if "All tickers" not in bundle or "Collection coverage" not in bundle:
        raise RuntimeError("The served bundle does not contain the instrument explorer")
    verify_instruments()
    if "mcp" in trial_services(candidate):
        verify_mcp()
    print("FACTORLAB_RESULT_VERIFICATION=passed", flush=True)


def restore(root: Path) -> None:
    test.install_model(root / "before.json")
    before = json.loads((root / "before.json").read_text())
    for service in trial_services(before):
        test.compose(
            test.DEPLOY / "compose.production.yml",
            "up",
            "-d",
            "--no-deps",
            "--force-recreate",
            service,
        )
        wait_healthy(service)
        [container] = test.inspect([f"factorlab-{service}-1"])
        if container["Image"] != before["services"][service]["image"]:
            raise RuntimeError(f"Rollback image mismatch: {service}")
    print("FACTORLAB_RESULT_ROLLBACK=restored", flush=True)


def apply(root: Path, commit: str, api_image: str, web_image: str) -> None:
    if root.exists():
        raise RuntimeError("Trial ID already exists")
    if (test.DEPLOY.parent / "state/images.env").exists():
        raise RuntimeError("Component pins exist; use the normal release workflow")
    if shutil.disk_usage(test.DEPLOY.parent).free < 2 * 1024**3:
        raise RuntimeError("Less than 2 GiB free on the VPS root filesystem")
    os.umask(0o077)
    root.mkdir(mode=0o700, parents=True)
    for filename in ("ui_test.py", "ingestion_test.py"):
        shutil.copy2(Path(__file__).with_name(filename), root / filename)
        (root / filename).chmod(0o600)
    version = f"0.0.0-trial.{commit[:12]}"
    ids = {
        "api-candidate": image_id(api_image, "api", commit, version),
        "web": image_id(web_image, "web", commit, version),
    }
    live = json.loads(
        test.compose(test.DEPLOY / "compose.production.yml", "config", "--format", "json")
    )
    services = trial_services(live)
    for service, unit in services.items():
        ids.setdefault(service, ids["api-candidate"] if unit == "api" else ids["web"])
    names = protected_names(services)
    protected = test.public_state(names)
    for service in services:
        [container] = test.inspect([f"factorlab-{service}-1"])
        live["services"][service]["image"] = container["Image"]
    candidate = candidate_model(live, ids)
    test.store(root / "before.json", live)
    test.store(root / "candidate.json", candidate)
    test.store(root / "protected.json", protected)
    (root / "commit").write_text(commit + "\n")
    test.compose(root / "candidate.json", "config", "--quiet")
    try:
        test.install_model(root / "candidate.json")
        for service in services:
            test.compose(
                test.DEPLOY / "compose.production.yml",
                "up",
                "-d",
                "--no-deps",
                "--force-recreate",
                service,
            )
            wait_healthy(service)
        verify(root)
    except Exception:
        restore(root)
        raise
    (root / "applied").touch(mode=0o600)
    print("FACTORLAB_RESULT_ROLLBACK=not-needed", flush=True)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("apply", "verify", "restore"))
    parser.add_argument("test_id")
    parser.add_argument("--commit")
    parser.add_argument("--api-image")
    parser.add_argument("--web-image")
    args = parser.parse_args()
    if os.geteuid() != 0 or not TRIAL_RE.fullmatch(args.test_id):
        raise RuntimeError("Run as root with a ui-<12 hex> trial ID")
    root = test.BASE / args.test_id
    with Path("/var/lock/factorlab-release.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        if args.command == "apply":
            if not args.commit or not COMMIT_RE.fullmatch(args.commit):
                raise RuntimeError("A full commit SHA is required")
            if args.test_id != f"ui-{args.commit[:12]}" or not args.api_image or not args.web_image:
                raise RuntimeError("Trial ID and both component images must match the commit")
            apply(root, args.commit, args.api_image, args.web_image)
        elif not root.is_dir():
            raise RuntimeError("Unknown trial ID")
        elif args.command == "verify":
            verify(root)
        else:
            restore(root)


if __name__ == "__main__":
    main()
