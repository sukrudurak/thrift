"""queue.py - Thrift Persistent (capability 4): a task queue that keeps going without "continue".

You add tasks and authorise them. `thrift-router work queue run` then takes the next authorised task,
writes its brief (with the few wiki sections it needs), picks the model and effort, saves a checkpoint,
lets the executor do the work, and runs Thrift Verify. Only VERIFIED counts as done. It carries on to the
next task by itself, and stops when:

  - every authorised task is finished, or the rest wait for your authorisation
  - a limit is reached: tasks per run, minutes, plan tokens or money (all in your settings)
  - Subscription Saver says to keep the rest of your allowance, or today's token cap is reached
  - you pause or stop it (from another terminal or the dashboard)

A failed task is tried again with the verification report attached, up to max_attempts. The same failure
twice in a row blocks the task instead of looping, and the failure is noted for Thrift Retro. A crash or a
closed window leaves the running task "interrupted"; the next run starts it again from its checkpoint
record. Checkpoints use `git stash create`, which records your working tree without changing it.

Only one process can run a project's queue at a time. Idea from astra-persistent-mode (MIT, see NOTICE).
"""

import time

from .. import nexus, paths
from . import brief as brief_mod
from . import common, executors, retro, route, verify, wiki

OPEN = ("pending", "running", "interrupted")
FINISHED = ("done", "unverified", "failed", "blocked", "cancelled")


class Queue:
    def __init__(self, project="."):
        self.root = common.project_root(project)
        self.dir = common.state_dir(self.root)
        self.file = self.dir / "queue.json"
        self.control_file = self.dir / "queue.control"
        self.lock_name = "queue-" + common.project_key(self.root)

    # ------------------------------------------------------------------ storage

    def load(self):
        return common.read_json(self.file, {"tasks": [], "runs": []}) or {"tasks": [], "runs": []}

    def _update(self, change):
        """Read, change and write under a lock, so tasks added by another process are never lost."""
        with paths.named_lock("work-" + self.lock_name):
            data = self.load()
            out = change(data)
            common.write_json(self.file, data)
            return out

    def task(self, task_id):
        t = next((t for t in self.load()["tasks"] if t["id"] == task_id), None)
        if not t:
            raise ValueError(f"No task {task_id}.")
        return t

    def _set(self, task_id, **fields):
        def change(data):
            for t in data["tasks"]:
                if t["id"] == task_id:
                    t.update(fields, updated=common.now())
                    return t
            raise ValueError(f"No task {task_id}.")
        return self._update(change)

    # ------------------------------------------------------------------ managing tasks

    def add(self, request, proof=None, after=(), authorise=False, title=None):
        common.require("queue")
        if proof:
            common.validate_command(proof, "user")  # refused now, not halfway through the night
        a = route.analyse(request)
        task = {"id": "t-" + common.fingerprint(request, common.now())[:8], "title": (title or request)[:90],
                "request": request, "proof": proof, "depends_on": list(after), "status": "pending",
                "authorised": bool(authorise), "attempts": 0, "failures": [], "checkpoints": [],
                "line": a["line"], "effort": a["effort"], "tier": a["tier"], "usage_tokens": 0,
                "usage_unknown_runs": 0, "created": common.now(), "updated": common.now(), "verify": None}

        def change(data):
            ids = {t["id"] for t in data["tasks"]}
            missing = [d for d in task["depends_on"] if d not in ids]
            if missing:
                raise ValueError(f"Unknown task(s) to wait for: {', '.join(missing)}")
            data["tasks"].append(task)
            return task
        out = self._update(change)
        common.audit(self.root, "queue", "added", id=task["id"], authorised=task["authorised"])
        return out

    def authorise(self, task_id=None):
        def change(data):
            done = []
            for t in data["tasks"]:
                if (task_id is None or t["id"] == task_id) and t["status"] in OPEN and not t["authorised"]:
                    t["authorised"], t["updated"] = True, common.now()
                    done.append(t["id"])
            return done
        out = self._update(change)
        common.audit(self.root, "queue", "authorised", ids=out)
        return out

    def cancel(self, task_id):
        t = self.task(task_id)
        if t["status"] == "running":
            self.control("stop")
        common.audit(self.root, "queue", "cancelled", id=task_id)
        return self._set(task_id, status="cancelled")

    def retry(self, task_id):
        t = self.task(task_id)
        if t["status"] not in ("failed", "blocked", "cancelled", "unverified"):
            raise ValueError(f"Task {task_id} is {t['status']}; only failed, blocked, cancelled or unverified "
                             "tasks can be tried again.")
        return self._set(task_id, status="pending", attempts=0, failures=[])

    def remove(self, task_id):
        def change(data):
            t = next((t for t in data["tasks"] if t["id"] == task_id), None)
            if not t or t["status"] == "running":
                raise ValueError("Only a task that isn't running can be removed.")
            data["tasks"].remove(t)
        self._update(change)

    def control(self, action):
        """pause or stop: the running process stops before its next task. clear: allow running again."""
        if action == "clear":
            if self.control_file.exists():
                self.control_file.unlink()
            return
        if action not in ("pause", "stop"):
            raise ValueError("Use pause, stop or clear.")
        paths.atomic_write_text(self.control_file, action)
        common.audit(self.root, "queue", action)

    def requested(self):
        try:
            return self.control_file.read_text(encoding="utf-8").strip() or None
        except OSError:
            return None

    def running(self):
        return nexus.lock_holder(self.lock_name)

    def summary(self):
        data = self.load()
        counts = {}
        for t in data["tasks"]:
            counts[t["status"]] = counts.get(t["status"], 0) + 1
        open_ = [t for t in data["tasks"] if t["status"] in OPEN]
        return {"counts": counts, "open": open_, "tasks": data["tasks"], "runs": data["runs"][-10:],
                "running": self.running(), "requested": self.requested()}

    # ------------------------------------------------------------------ running

    def _next(self, data):
        done = {t["id"] for t in data["tasks"] if t["status"] == "done"}
        for t in data["tasks"]:
            if t["status"] in ("pending", "interrupted") and t["authorised"] and set(t["depends_on"]) <= done:
                return t
        return None

    def run(self, executor=None, config=None, say=print, max_tasks=None, now=time.monotonic):
        common.require("queue", config)
        config = config if config is not None else paths.load_config()
        limits = {**common.settings(config)["queue"]}
        if max_tasks:
            limits["max_tasks_per_run"] = int(max_tasks)
        lock = nexus.acquire(self.lock_name)
        started, finished, tokens, stop = now(), 0, 0, None
        run_id = "r-" + common.fingerprint(common.now(), id(lock))[:8]
        try:
            self.control("clear")
            self._update(lambda d: d["runs"].append({"id": run_id, "started": common.now(), "status": "running"}))
            # a task left "running" by a crash is interrupted: it starts again, and its attempt counts
            self._update(lambda d: [t.update(status="interrupted", updated=common.now())
                                    for t in d["tasks"] if t["status"] == "running"])
            executor = executor or executors.make(config)
            while True:
                req = self.requested()
                if req:
                    stop = f"{req} requested"
                    break
                if finished >= limits["max_tasks_per_run"]:
                    stop = f"reached the limit of {limits['max_tasks_per_run']} task(s) per run"
                    break
                if (now() - started) / 60 >= limits["max_minutes"]:
                    stop = f"reached the time limit of {limits['max_minutes']} minutes"
                    break
                if tokens >= limits["max_plan_tokens"]:
                    stop = f"reached the plan token limit ({tokens:,} of {limits['max_plan_tokens']:,})"
                    break
                data = self.load()
                task = self._next(data)
                if not task:
                    waiting = [t for t in data["tasks"] if t["status"] in OPEN and not t["authorised"]]
                    stop = (f"{len(waiting)} task(s) wait for your authorisation" if waiting
                            else "no authorised task left")
                    break
                try:
                    used = self._work(task, executor, config, limits, say)
                except executors.Paused as p:
                    self._set(task["id"], status="pending")
                    stop = str(p)
                    break
                tokens += used
                finished += 1
        finally:
            def close(d):
                for r in d["runs"]:
                    if r["id"] == run_id:
                        r.update(status="stopped", ended=common.now(), reason=stop or "ended", tasks=finished,
                                 plan_tokens=tokens)
            self._update(close)
            nexus.release(self.lock_name, lock)
        say(f"⏹ Queue stopped: {stop}. {finished} attempt(s) this run, about {tokens:,} plan tokens.")
        common.audit(self.root, "queue", "run stopped", reason=stop, tasks=finished, tokens=tokens)
        return {"stopped": stop, "tasks": finished, "tokens": tokens}

    def _work(self, task, executor, config, limits, say):
        attempt = task["attempts"] + 1
        say(f"▶ {task['id']} (attempt {attempt}/{limits['max_attempts']}): {task['title']}")
        knowledge, _ = wiki.retrieve(self.root, task["request"])
        b = brief_mod.build(task["request"], self.root, proof=task.get("proof"), extra_context=knowledge)
        text = b["markdown"]
        if task["failures"]:
            last = task["failures"][-1]
            text += "\n\n" + common.as_data("previous attempt's verification", last["why"][:800])
        _, head = common.git(["rev-parse", "HEAD"], self.root)
        _, stash = common.git(["stash", "create"], self.root)
        checkpoint = {"at": common.now(), "head": head.strip()[:40] or None, "worktree": stash.strip()[:40] or None,
                      "note": "restore your files with: git stash apply <worktree> (only if you want to)"}
        self._set(task["id"], status="running", attempts=attempt, brief_id=b["id"],
                  checkpoints=(task["checkpoints"] + [checkpoint])[-5:])
        op_id = executors.start_op("work", task_id=task["id"], tier=task["tier"])
        result = executor.run(text, self.root, task["line"], task["effort"], limits["task_timeout_seconds"], op_id)
        used = sum((result.get("usage") or {}).values())
        unknown = 1 if result.get("unknown") else 0
        fresh = self.task(task["id"])
        if fresh["status"] == "cancelled":
            return used
        report = verify.run(self.root, b, proof=task.get("proof"), source="user", config=config)
        update = {"usage_tokens": fresh["usage_tokens"] + used,
                  "usage_unknown_runs": fresh["usage_unknown_runs"] + unknown,
                  "verify": {"id": report["id"], "status": report["status"], "why": report["why"]}}
        if not result.get("ok"):
            report["why"] = f"The executor reported a problem: {result.get('error')}. " + report["why"]
        if report["status"] == "VERIFIED" and result.get("ok"):
            self._set(task["id"], status="done", **update)
            say(f"✅ {task['id']} VERIFIED")
            if wiki.exists(self.root):
                wiki.record(self.root, "feature", task["title"], f"Verified by Thrift ({report['id']}).",
                            report["changed_files"][:8])
                wiki.complete_task(self.root, task["title"][:40])
            return used
        if report["status"] == "UNVERIFIED" and result.get("ok"):
            self._set(task["id"], status="unverified", **update)
            say(f"❔ {task['id']} finished but UNVERIFIED: {report['why']}")
            return used
        fp = retro.normalise(report["why"] + "\n" + "\n".join(e["tail"] for e in report["commands"]))
        retro.observe(self.root, f"queue {task['id']}", report["why"] + "\n" + "\n".join(
            e["tail"][-400:] for e in report["commands"]), report["changed_files"][:5])
        failures = fresh["failures"] + [{"at": common.now(), "status": report["status"], "why": report["why"],
                                         "fp": common.fingerprint(fp)}]
        same = [f for f in failures[-limits["same_failure_limit"]:] if f["fp"] == failures[-1]["fp"]]
        if report["status"] == "BLOCKED":
            status = "blocked"
        elif len(same) >= limits["same_failure_limit"]:
            status = "blocked"
            failures[-1]["why"] += " (the same failure repeated, so the queue stopped retrying it)"
        elif attempt >= limits["max_attempts"]:
            status = "failed"
        else:
            status = "pending"
        self._set(task["id"], status=status, failures=failures[-6:], **update)
        say(f"{'⛔' if status == 'blocked' else '❌' if status == 'failed' else '🔁'} {task['id']} "
            f"{report['status']}: {report['why'][:160]}")
        return used
