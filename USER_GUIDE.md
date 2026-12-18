# Thrift Work user guide

Thrift Work helps an AI do development work for less: a short brief instead of a long prompt, only the project knowledge a task needs, the cheapest suitable model, and "done" only when there is proof. Everything here is part of Thrift and uses Thrift's budgets, ledger and Subscription Saver.

## Before you start

- Install or upgrade Thrift: `python -m pip install --user --pre --upgrade thrift-router`
- Work in a git repository and commit your changes first. Thrift Work records checkpoints and compares changes with git.
- The default executor is your Claude plan through Claude Code (`claude`). Install Claude Code and sign in with your plan. No API key is used.
- Try anything first with `--demo`: a simulated executor that sends nothing.

## Five minutes, step by step

```bash
cd my-project
thrift-router work status                       # what's on, which providers are here
thrift-router work wiki init                    # a small wiki in docs/wiki, written from your code
thrift-router work instructions                 # is CLAUDE.md longer than it needs to be? (changes nothing)
thrift-router work route "Add CSV export"       # which model and effort, and the estimate
thrift-router work brief "Add CSV export to the report page. Keep the PDF export as it is."
thrift-router work start "Add CSV export to the report page" --demo   # practise the whole flow
```

When you are happy, drop `--demo`. Thrift will ask Claude Code (on your plan) to do the work, then check it.

## Scenarios

**"Fix this bug and make sure it's really fixed."**

```bash
thrift-router work start "The total is wrong when a discount is 100%. Fix it." --proof "python -m pytest tests/test_totals.py -q"
```

You get VERIFIED only if your proof command and the tests pass, the change has evidence for the request, no placeholder code was added and no test was weakened.

**"Work through my list tonight."**

```bash
thrift-router work queue add "Add CSV export" --authorise
thrift-router work queue add "Add a test for CSV export" --after t-1a2b3c4d --authorise
thrift-router work queue add "Rename the old export module"          # waits for you to authorise it
thrift-router work queue run
thrift-router work queue list                    # in the morning
```

It stops on its own at your limits, when Subscription Saver wants to keep allowance for you, or when only unauthorised tasks are left. Pause or stop it from another terminal (`work queue pause`) or from the dashboard.

**"Make the test suite faster overnight."**

```bash
thrift-router work overnight run --metric "python tools/time_tests.py" --name seconds --direction lower \
    --may-change "src/*.py" --read-only "tests/*"
```

Each try is one commit on `thrift-overnight/<tag>`. Only improvements are kept. In the morning read the report and merge the branch yourself if you like it.

**"Our CLAUDE.md has grown too long."**

```bash
thrift-router work instructions                 # the diff and the tokens saved per request
thrift-router work instructions --apply         # after a backup
thrift-router work instructions --restore       # if you change your mind
```

**"The AI keeps making the same mistake."**

```bash
thrift-router work retro observations           # repeated failures, counted
thrift-router work retro draft OBS_ID           # a drafted lesson
thrift-router work retro add --mistake "..." --cause "..." --fix "..." --rule "Run the migration test before finishing."
thrift-router work retro propose L-1234abcd     # one line for CLAUDE.md, as a diff
thrift-router work instructions --apply
```

**"Is it safe to release?"**

```bash
thrift-router work regress --baseline           # before the change
thrift-router work regress                      # after: new failures, missing tests, slower tests
thrift-router work guard --snapshot             # before; then `work guard` after: API breaks, duplicates, rewrites
thrift-router work deps                         # unused, undeclared, licences; add --security to scan
thrift-router work release --write RELEASE_READINESS.md
```

Thrift never publishes. It tells you the commands to run yourself once everything passes.

## Settings

Beginners need nothing: every capability is on, none of them spends anything until you start a run, and the limits are cautious. To change things:

```bash
thrift-router work settings --disable overnight          # switch a capability off
thrift-router work settings --executor codex              # use your ChatGPT plan instead (turn Codex on first)
thrift-router work settings --allow-program bench-tool    # allow a program in your proof commands
thrift-router work settings --route-in-ask on             # let the effort router replace the paid receptionist
```

Advanced settings go in `~/.thrift-router/config.json` under `"work"`:

```json
{
  "work": {
    "queue": {"max_tasks_per_run": 20, "max_attempts": 2, "max_minutes": 120, "max_plan_tokens": 2000000,
              "same_failure_limit": 2, "task_timeout_seconds": 1800},
    "overnight": {"max_tries": 30, "max_minutes": 480, "try_timeout_seconds": 600, "max_plan_tokens": 3000000},
    "executor": "claude-code",
    "executor_command": "",
    "extra_programs": [],
    "wiki_dir": "docs/wiki",
    "spec_dir": "docs/specs",
    "context_tokens": 1500,
    "route_min_confidence": 0.75
  }
}
```

A local-model agent can do the work with `"executor": "command"` and `"executor_command": "my-agent --yes"` (add `my-agent` to `extra_programs`). Thrift gives it the brief on standard input and records its usage as unknown.

## The dashboard

`thrift-router --web` (or `--web --demo` to practise) has a 🧰 Work tab: tasks with authorise, run, pause, stop, cancel and retry; the latest verification reports; release readiness and feature completion; a wiki search; lessons you can delete; switches for each capability; the providers found and your limits; and a history of everything Thrift Work did.

## What the statuses mean

| Status | Meaning |
|---|---|
| VERIFIED | The proof command and tests passed, every requirement has evidence in the change, no placeholder code, no weakened tests |
| PARTIALLY IMPLEMENTED | The checks pass, but something is missing or suspicious |
| FAILED | A check failed |
| BLOCKED | No check could run (refused, missing or timed out) |
| UNVERIFIED | Nothing to check against, or nothing changed |

A line that mentions words such as "not implemented" on purpose (an error message, say) can end with the comment `thrift-verify: ignore`, so Thrift Verify doesn't count it as placeholder code.
