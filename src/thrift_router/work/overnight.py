"""overnight.py - Thrift Overnight (capability 5): push one number while you are away.

You give it a command that prints a number (test time, bundle size, a benchmark score), say whether
higher or lower is better and which files it may change. Thrift then:

  1. checks your working tree is clean and creates its own branch, thrift-overnight/<tag>
  2. measures the baseline first; if that fails there is nothing to compare against, so it stops
  3. asks the executor for one change per try, commits it, measures again
  4. keeps the commit if the number got better (or stayed equal with less code), otherwise resets the
     branch to the last kept commit with `git reset --keep`, which never touches untracked files
  5. discards a try that edits a file outside the allowed list or touches the judge (the metric script
     and the files you mark read-only): the number would improve while the code didn't
  6. stops at the time, try, token or money limit, when Subscription Saver says so, when you stop it, or
     after three tries in a row with no change
  7. runs the full test suite on the best commit, writes results.tsv and a report, and goes back to the
     branch you started on. It never merges, pushes or touches any other branch.

Idea from astra-overnight and Karpathy's autoresearch (MIT, see NOTICE).
"""

import fnmatch
import hashlib
import re
import time
from pathlib import Path

from .. import paths
from ..audit.scan import SKIP_DIRS
from . import common, executors

HEADER = "try\tcommit\tmetric\tseconds\tstatus\tdescription\n"


class Refused(ValueError):
    pass


def parse_metric(text, name=None):
    """The number: 'name: 12.3' when a name is given, else the last number in the output."""
    if name:
        m = re.findall(rf"(?mi)^\s*{re.escape(name)}\s*[:=]\s*(-?\d+(?:\.\d+)?)", text or "")
        return float(m[-1]) if m else None
    m = re.findall(r"-?\d+(?:\.\d+)?", text or "")
    return float(m[-1]) if m else None


def _hash_files(root, patterns):
    h = hashlib.sha256()
    for f in sorted(common.project_files(root)):
        if any(fnmatch.fnmatch(f, p) for p in patterns):
            h.update(f.encode())
            h.update((Path(root) / f).read_bytes())
    return h.hexdigest()


def _status(root):
    _, out = common.git(["status", "--porcelain", "--untracked-files=all"], root)
    files = []
    for ln in out.splitlines():
        if len(ln) > 3:
            name = ln[3:].strip().strip('"')
            files.append(name.split(" -> ")[-1])
    return [f for f in files if not any(part in SKIP_DIRS or part.startswith(".pytest") for part in f.split("/"))
            and Path(f).suffix not in (".pyc", ".pyo")]


def _git_ok(root, *args):
    code, out = common.git(list(args), root)
    if code != 0:
        raise Refused(f"git {' '.join(args[:2])} failed: {out.strip()[:200]}")
    return out.strip()


class Overnight:
    def __init__(self, project, metric_cmd, direction="lower", may_change=(), read_only=(), name=None, tag=None,
                 config=None, executor=None, say=print, now=time.monotonic):
        common.require("overnight", config)
        self.root = common.project_root(project)
        self.config = config if config is not None else paths.load_config()
        self.limits = common.settings(self.config)["overnight"]
        if direction not in ("lower", "higher"):
            raise ValueError("direction must be lower or higher")
        self.argv = common.validate_command(metric_cmd, "user", self.config)
        if not may_change:
            raise ValueError("Say which files the loop may change (for example --may-change 'src/*.py').")
        self.direction, self.name, self.say, self.now = direction, name, say, now
        self.may_change = list(may_change)
        judge = [a for a in self.argv[1:] if (self.root / a).is_file()]
        self.read_only = list(read_only) + judge
        self.tag = tag or time.strftime("%Y%m%d-%H%M")
        self.branch = f"thrift-overnight/{self.tag}"
        self.dir = common.state_dir(self.root) / "overnight" / self.tag
        self.executor = executor
        self.control_file = common.state_dir(self.root) / "overnight.control"

    def better(self, new, best):
        return new < best if self.direction == "lower" else new > best

    def measure(self):
        r = common.run_command(self.argv, self.root, timeout=self.limits["try_timeout_seconds"], source="user",
                               config=self.config)
        (self.dir / "run.log").write_text(r["tail"], encoding="utf-8")
        value = None if r["code"] != 0 or r["timed_out"] else parse_metric(r["tail"], self.name)
        return value, r

    def log(self, n, commit, value, seconds, status, description):
        with (self.dir / "results.tsv").open("a", encoding="utf-8") as f:
            f.write(f"{n}\t{commit[:8]}\t{'' if value is None else value}\t{seconds}\t{status}\t"
                    f"{' '.join(description.split())[:120]}\n")

    def prepare(self):
        if not common.is_git(self.root):
            raise Refused("Thrift Overnight needs a git repository (each try is a commit it can undo).")
        _, porcelain = common.git(["status", "--porcelain"], self.root)
        tracked_changes = [ln for ln in porcelain.splitlines() if ln and not ln.startswith("??")]
        if tracked_changes:
            raise Refused("Your working tree has uncommitted changes. Commit or stash them first, so the loop can "
                          "never mix its tries with your work.")
        code, _ = common.git(["rev-parse", "--verify", "--quiet", self.branch], self.root)
        if code == 0:
            raise Refused(f"Branch {self.branch} already exists. Choose another --tag.")
        self.start_branch = _git_ok(self.root, "rev-parse", "--abbrev-ref", "HEAD")
        self.start_commit = _git_ok(self.root, "rev-parse", "HEAD")
        self.untracked_before = set(_status(self.root))  # only untracked files remain at this point
        _git_ok(self.root, "checkout", "-q", "-b", self.branch)
        self.dir.mkdir(parents=True, exist_ok=True)
        paths.atomic_write_text(self.dir / "results.tsv", HEADER)
        if self.control_file.exists():
            self.control_file.unlink()

    def _idea_brief(self, best, history):
        rows = "".join(history[-8:])
        return "\n".join([
            f"Goal: make the number printed by `{' '.join(self.argv)}` {self.direction}"
            + (f" (the line '{self.name}: N')" if self.name else "") + f". The best so far is {best}.",
            "", "Make ONE small change for ONE idea, then stop. Thrift measures it and keeps it only if the "
            "number improves; simpler code that keeps the same number is also kept.",
            "", "May change only: " + ", ".join(self.may_change),
            "Read-only (never edit): " + (", ".join(self.read_only) or "the metric command's files"),
            "No new packages, no network calls, no changes to tests that score the result.",
            "", "Earlier tries (try, commit, metric, seconds, status, description):",
            common.as_data("results so far", rows or "(none yet)"),
            "", "Reply with one line saying what you tried."])

    def run(self):
        self.prepare()
        started, tokens, kept, n = self.now(), 0, [], 0
        stop, no_change = None, 0
        try:
            value, r = self.measure()
            self.log(0, self.start_commit, value, r["seconds"], "keep" if value is not None else "crash", "baseline")
            if value is None:
                stop = "the baseline did not print a number, so there is nothing to compare against"
                return self.finish(stop, None, None, tokens)
            baseline = best = value
            self.untracked_before |= set(_status(self.root))  # files the metric command itself writes
            best_commit = self.start_commit
            self.say(f"📏 baseline {baseline}")
            executor = self.executor or executors.make(self.config)
            judge_hash = _hash_files(self.root, self.read_only) if self.read_only else None
            while True:
                if self.control_file.exists():
                    stop = "stop requested"
                    break
                if n >= self.limits["max_tries"]:
                    stop = f"reached {self.limits['max_tries']} tries"
                    break
                if (self.now() - started) / 60 >= self.limits["max_minutes"]:
                    stop = f"reached the time limit of {self.limits['max_minutes']} minutes"
                    break
                if tokens >= self.limits["max_plan_tokens"]:
                    stop = f"reached the plan token limit ({tokens:,})"
                    break
                n += 1
                history = (self.dir / "results.tsv").read_text(encoding="utf-8").splitlines(True)[1:]
                op = executors.start_op("overnight", tag=self.tag, try_number=n)
                try:
                    res = executor.run(self._idea_brief(best, history), self.root, "sonnet", "medium",
                                       self.limits["try_timeout_seconds"], op)
                except executors.Paused as p:
                    stop = str(p)
                    n -= 1
                    break
                tokens += sum((res.get("usage") or {}).values())
                idea = (res.get("text") or res.get("error") or "").strip().splitlines()[:1]
                idea = idea[0] if idea else "(no description)"
                changed = [f for f in _status(self.root) if f not in self.untracked_before]
                if not changed:
                    no_change += 1
                    self.log(n, "-", None, 0, "no-change", idea)
                    if no_change >= 3:
                        stop = "three tries in a row changed nothing (out of ideas)"
                        break
                    continue
                no_change = 0
                outside = [f for f in changed if not any(fnmatch.fnmatch(f, p) for p in self.may_change)]
                judge_touched = judge_hash and _hash_files(self.root, self.read_only) != judge_hash
                if outside or judge_touched:
                    self._undo_worktree(changed)
                    why = "edited the judge" if judge_touched else "changed files outside the allowed list: " + \
                        ", ".join(outside[:3])
                    self.log(n, "-", None, 0, "discard", f"{why}; {idea}")
                    continue
                _git_ok(self.root, "add", "--", *changed)
                _git_ok(self.root, *_identity(self.root), "commit", "-q", "-m", f"overnight try {n}: {idea[:60]}")
                commit = _git_ok(self.root, "rev-parse", "HEAD")
                value, r = self.measure()
                if value is None:
                    self._reset(best_commit, commit)
                    self.log(n, commit, None, r["seconds"], "crash", idea)
                    from . import retro
                    retro.observe(self.root, f"overnight {self.tag}", r["tail"], changed)
                    continue
                simpler = value == best and _net_lines(self.root, commit) < 0
                if self.better(value, best) or simpler:
                    best, best_commit = value, commit
                    kept.append({"try": n, "commit": commit[:8], "value": value, "idea": idea})
                    self.log(n, commit, value, r["seconds"], "keep", idea + (" (simpler)" if simpler else ""))
                    self.say(f"✅ try {n}: {value} (kept)")
                else:
                    self._reset(best_commit, commit)
                    self.log(n, commit, value, r["seconds"], "discard", idea)
                    self.say(f"↩ try {n}: {value} (discarded)")
            return self.finish(stop, baseline, best, tokens, best_commit, kept, n)
        except BaseException:
            self._return_home()
            raise

    def _identity_args(self):
        return _identity(self.root)

    def _undo_worktree(self, changed):
        """Undo a try that was never committed: restore tracked files and remove only files the try created."""
        tracked = [f for f in changed if common.git(["ls-files", "--error-unmatch", "--", f], self.root)[0] == 0]
        if tracked:
            _git_ok(self.root, "checkout", "-q", "--", *tracked)
        for f in changed:
            if f not in tracked and f not in self.untracked_before and (self.root / f).is_file():
                (self.root / f).unlink()

    def _reset(self, best_commit, expected_head):
        branch = _git_ok(self.root, "rev-parse", "--abbrev-ref", "HEAD")
        head = _git_ok(self.root, "rev-parse", "HEAD")
        if branch != self.branch or head != expected_head:
            raise Refused(f"Expected to be on {self.branch} at the try's commit; stopping instead of resetting.")
        _git_ok(self.root, "reset", "-q", "--keep", best_commit)

    def _return_home(self):
        code, _ = common.git(["checkout", "-q", getattr(self, "start_branch", "HEAD")], self.root)
        return code == 0

    def finish(self, stop, baseline, best, tokens, best_commit=None, kept=(), tries=0):
        tests = None
        test_cmd = common.detect_test_command(self.root)
        if best_commit and test_cmd:
            tests = common.run_command(test_cmd, self.root, timeout=1800, source="thrift", config=self.config)
        rows = (self.dir / "results.tsv").read_text(encoding="utf-8").splitlines()[1:]
        counts = {}
        for row in rows:
            st = row.split("\t")[4] if len(row.split("\t")) > 4 else "?"
            counts[st] = counts.get(st, 0) + 1
        _, stat = common.git(["diff", "--stat", self.start_commit, self.branch], self.root)
        home = self._return_home()
        report = {"tag": self.tag, "branch": self.branch, "stopped": stop, "baseline": baseline, "best": best,
                  "best_commit": (best_commit or "")[:8], "tries": tries, "counts": counts, "kept": list(kept),
                  "plan_tokens": tokens, "tests": None if not tests else {"code": tests["code"], "tail": tests["tail"][-600:]},
                  "diff_stat": stat.strip()[-1500:], "back_on": self.start_branch if home else self.branch}
        md = [f"# Thrift Overnight {self.tag}", "", f"Stopped: {stop}", f"Branch: `{self.branch}` (not merged, not "
              f"pushed)", f"Baseline: {baseline}  ·  best: {best} at {report['best_commit'] or '-'}",
              f"Tries: {tries} ({', '.join(f'{k} {v}' for k, v in counts.items())})",
              f"Plan tokens used: about {tokens:,}", ""]
        md += ["## Changes that helped"] + [f"- try {k['try']} ({k['commit']}): {k['value']} — {k['idea']}"
                                           for k in kept] if kept else ["No try beat the baseline."]
        if tests:
            md += ["", f"## Full tests on the best commit: exit {tests['code']}", "```", tests["tail"][-600:], "```"]
        if stat.strip():
            md += ["", "## Diff from the start", "```", stat.strip()[-1500:], "```"]
        md += ["", f"Review it with `git log {self.branch}` and merge it yourself if you want it."]
        paths.atomic_write_text(self.dir / "report.md", "\n".join(md) + "\n")
        common.write_json(self.dir / "report.json", report)
        common.audit(self.root, "overnight", "finished", tag=self.tag, stopped=stop, best=best, baseline=baseline)
        self.say(f"🌙 Overnight finished: {stop}. Best {best} (baseline {baseline}).")
        return report


def _identity(root):
    code, out = common.git(["config", "user.email"], root)
    return [] if code == 0 and out.strip() else ["-c", "user.name=Thrift Overnight", "-c",
                                                 "user.email=thrift-overnight@localhost"]


def _net_lines(root, commit):
    _, out = common.git(["diff", "--numstat", f"{commit}~1", commit], root)
    total = 0
    for ln in out.splitlines():
        parts = ln.split("\t")
        if len(parts) >= 2 and parts[0].isdigit() and parts[1].isdigit():
            total += int(parts[0]) - int(parts[1])
    return total


def stop(project):
    f = common.state_dir(common.project_root(project)) / "overnight.control"
    paths.atomic_write_text(f, "stop")


def reports(project):
    d = common.state_dir(common.project_root(project)) / "overnight"
    return [common.read_json(p / "report.json") for p in sorted(d.iterdir(), reverse=True)
            if (p / "report.json").exists()] if d.exists() else []
