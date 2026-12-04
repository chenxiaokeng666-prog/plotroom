# Contributing

## Setup and checks

Plotroom uses [uv](https://docs.astral.sh/uv/). CI runs these checks on Python 3.14 and 3.15, with
the tests in parallel (see the next section):

```sh
uv sync --locked
uv run ruff check src tests
uv run ruff format --check src tests
uv run pyright
uv run python tests/depcheck.py
uv run pytest
```

To use the other Python version, set `UV_PYTHON=3.15` for the `uv` commands. That alone does not
change what pyright checks against, because `pyproject.toml` sets `pythonVersion` to 3.14. To
type-check as CI does on 3.15, pass the version too:

```sh
UV_PYTHON=3.15 uv run pyright --pythonversion 3.15
```

## How CI runs the tests

`uv run pytest` runs the suite serially, with no per-test timeout. CI runs it in parallel with
[pytest-xdist](https://pytest-xdist.readthedocs.io/), and this is the same command:

```sh
uv run pytest -n auto --dist worksteal --durations=25 \
  -o faulthandler_timeout=300 -o faulthandler_exit_on_timeout=true
```

`-n auto` starts one worker per CPU; use `-n 4` for a fixed number. `--dist worksteal` lets an idle
worker take tests queued on a busy one. The `Tests` step is limited to 12 minutes and each `check`
job to 15.

Tests run in any order and next to each other, so a test must not share a process, a port, a
temporary directory or a file under `HOME` with another. Use `tmp_path`, port 0 or the `held_port`
fixture, and wait on events with the helpers in `tests/patience.py`.

## Slow tests

`--durations=25` lists the 25 slowest test phases (setup, call or teardown) at the end of the run.
In CI the list is in the log of the `Tests` step. It also works on a serial run or on one file.

## Hung tests

With the CI command, a test that runs for 300 seconds, sync or async, makes its worker print the
stacks of all its threads and exit. The run starts a new worker, finishes the other tests and fails
with the test's name:

```text
worker 'gw0' crashed while running 'tests/test_example.py::test_name'
```

In CI that name appears only if the test's 300 seconds run out, and the new worker and the rest of
the run finish, before the `Tests` step reaches its 12 minutes. Whichever limit expires first
decides: a test that starts more than about seven minutes into the step is cut off by the step
timeout instead, and the failure names only the step.

The stacks are earlier in the output. For a sync test they show the line it is stuck on; for an
async test stuck at an `await` they show only the event loop, so go by the test's name. The worker
exits without running any teardown, so after a local run check for child processes the test left
behind.

A hang outside a test is not covered: collection, worker shutdown, or teardown after a test has
already failed (pytest cancels the timer at the failure). In CI the `Tests` step then times out,
and the failure names the step, not a test. A local run has no step limit, so stop it yourself.
How far the output got tells the cases apart:

- Collection: it stops after `created: N/N workers`, and the `N workers [M items]` line never
  appears. No test has started, so there is none to name.
- Teardown after a failure: add `-v` to the CI command, which prints each result with its worker.
  The last result from the worker (`gwN`) that goes quiet is the `FAILED` or `ERROR` line of the
  stuck test.
- Worker shutdown: the results reach `[100%]` and no summary follows. Every test has finished, so
  `-v` does not point to a culprit.

The 300 seconds are well above the 60-second guard in `tests/patience.py`, so a wait that reaches
its guard fails with its own message first. `PLOTROOM_TEST_PATIENCE` scales that guard for a slow
machine; if you set it high, raise `faulthandler_timeout` with it or leave the two `-o` options out.
