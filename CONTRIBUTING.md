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

To use the other Python version, set `UV_PYTHON=3.15` for the `uv` commands.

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

The stacks are earlier in the output. For a sync test they show the line it is stuck on; for an
async test stuck at an `await` they show only the event loop, so go by the test's name. The worker
exits without running any teardown, so after a local run check for child processes the test left
behind.

A hang outside a test is not covered: collection, worker shutdown, or teardown after a test has
already failed (pytest cancels the timer at the failure). In CI the `Tests` step then times out,
and the failure names the step, not a test. To find it, run the CI command locally with `-v`, which
prints each test as it finishes.

The 300 seconds are well above the 60-second guard in `tests/patience.py`, so a wait that reaches
its guard fails with its own message first. `PLOTROOM_TEST_PATIENCE` scales that guard for a slow
machine; if you set it high, raise `faulthandler_timeout` with it or leave the two `-o` options out.
