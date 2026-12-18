"""Thrift Work: plan, run, check and remember development work for less.

Fourteen capabilities, all under the Thrift name and all built on the parts Thrift already has.
None of them makes a model call unless you start one, and every model call goes through the same
budgets, ledger and Subscription Saver as the rest of Thrift.

  instructions  tighten CLAUDE.md and AGENTS.md (extends the audit's CLAUDE.md checks)
  brief         turn a rough request into a short task brief
  spec          a versioned plan for bigger work
  queue         Thrift Persistent: a task queue that keeps going without "continue"
  overnight     Thrift Overnight: push one number with kept or reverted tries
  route         Thrift's effort router: which model and effort before anything is spent
  verify        evidence-based completion: VERIFIED only with proof
  retro         lessons from repeated mistakes, stored in the playbook
  wiki          project knowledge in docs/wiki, retrieved a few pages at a time
  guard         Architecture Guardian
  parity        Feature Parity Auditor
  regress       Regression Guardian
  deps          Dependency Auditor
  release       Release Guardian

The ideas behind capabilities 1 to 9 come from "101 percent of Astra 6.3" by 51bodila (MIT):
https://github.com/51bodila/101-percent-of-astra-6.3 . Thrift's code is its own; see NOTICE in
this folder for the licence text.
"""

CAPABILITIES = ("instructions", "brief", "spec", "queue", "overnight", "route", "verify", "retro", "wiki",
                "guard", "parity", "regress", "deps", "release")
