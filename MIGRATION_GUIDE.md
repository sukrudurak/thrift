# Migration guide: 0.28.x to 0.29.0b1

Nothing you use today changes unless you choose it. No settings, ledger or data migration is needed.

## What stays the same

- Every existing command, option and setting works as before.
- `ask()` routing is unchanged: the paid receptionist still decides the starting step unless you switch the effort router on.
- The ledger, budgets, Nexus runs, memory and playbook keep their formats.

## What is new and opt-in

- `thrift-router work …` and the dashboard's 🧰 Work tab. Nothing runs until you use them.
- A `"work"` block in your settings (missing means the defaults). Old config files need no change.
- New data under `~/.thrift-router/work/<project>/` (queue, briefs, reports, lessons, baselines, backups, audit history).
- New files in a project only when you ask for them: `docs/wiki/` (`work wiki init` or a recorded entry), `docs/specs/` (`work spec`), `FEATURES.json` and `docs/architecture-rules.json` (written by you).

## Two small internal changes

- `playbook.rank()` is a new public function (the playbook's BM25 ranking for any list). `playbook.search()` returns exactly what it did.
- Long-context mode's `rank()` now uses that shared ranking. Its results are the same; the tests for it are unchanged.

## Turning on the effort router in chat

```bash
thrift-router work settings --route-in-ask on
```

When it is confident (75% by default) it decides the starting step locally and the receptionist call is skipped. When it isn't, the receptionist decides as before. Turn it off again with `--route-in-ask off`.

## Going back

`python -m pip install --user thrift-router==0.28.0b6`. The `work` folder in your data folder and any `docs/wiki` or `docs/specs` files can stay; older versions ignore them.
