"""Opt-in pytest sharding for CI. Keep each module together for shared fixtures."""

import json
from pathlib import Path

import pytest


WEB_API = "tests/test_web_api.py"
# Mean of the 3.11 and 3.12 module times (seconds) from Actions run 51527132212.
# Only slow files need estimates. This is not a list of tests to collect.
SECONDS = json.loads(Path(__file__).with_name("ci_timings.json").read_text(encoding="utf-8"))


def pytest_addoption(parser):
    parser.addoption("--ci-shard", help="Run the web API tests or one numbered shard (e.g. 1/6)")


def assign_modules(paths, count):
    """Place the slowest modules first, breaking ties consistently on every runner."""
    loads = [0] * count
    assignment = {}
    for path in sorted(set(paths), key=lambda p: (-SECONDS.get(p, 1), p)):
        if path == WEB_API:
            assignment[path] = "web"
            continue
        slot = min(range(count), key=loads.__getitem__)
        loads[slot] += SECONDS.get(path, 1)
        assignment[path] = f"{slot + 1}/{count}"
    return assignment


@pytest.hookimpl(trylast=True)
def pytest_collection_modifyitems(config, items):
    # Let pytest apply its regular marker filters first (in particular, -m "not pg").
    shard = config.getoption("--ci-shard")
    if not shard:
        return
    if shard == "web":
        count = 1
    else:
        try:
            index, count = map(int, shard.split("/"))
        except ValueError:
            raise pytest.UsageError("expected --ci-shard web or N/M") from None
        if not 1 <= index <= count:
            raise pytest.UsageError("expected 1 <= N <= M for --ci-shard N/M")

    paths = [item.nodeid.split("::", 1)[0] for item in items]
    assignment = assign_modules(paths, count)
    selected, deselected = [], []
    for item, path in zip(items, paths):
        (selected if assignment[path] == shard else deselected).append(item)
    config.hook.pytest_deselected(items=deselected)
    items[:] = selected
