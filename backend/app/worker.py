"""Durable PostgreSQL leased tasks; only the isolated runner executes code.

One slot means one actual submitted sandbox, not one batch of test cases. Tests
within a judge task run sequentially. An uncertain dispatch is never retried
blindly. Unconfirmed remote executions remain quarantined after business timeout.
"""

from __future__ import annotations

import logging
import argparse
import signal
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from datetime import timedelta

from sqlalchemy import case as sql_case, func, or_, select, text

from app.config import settings
from app.db import SessionLocal
from app.models import Project, Run, User, utcnow
from app.services.execution import ACTIVE, aggregate_results, aware, compare_output, normalize_result
from app.services.runner import (
    DispatchUncertain,
    InvalidProject,
    RunnerDisabled,
    RunnerError,
    RunnerTerminalError,
    ExecutionPolicy,
    make_runner,
)

logger = logging.getLogger(__name__)


class ExecutionWorker:
    def __init__(self, session_factory=SessionLocal, *, config=settings, runner_factory=None, clock=utcnow):
        self.sessions = session_factory
        self.config = config
        self.runner_factory = runner_factory or (lambda: make_runner(config))
        self.clock = clock
        self.concurrency = max(1, min(8, config.worker_concurrency))
        self.stop = threading.Event()
        self.futures = {}

    @staticmethod
    def quarantined():
        return Run.result_json["quarantined"].as_boolean().is_(True)

    def _platform_error(self, run, message, now, *, quarantine=None):
        if quarantine is None:
            quarantine = any(
                item.get("state") in {"dispatching", "running", "uncertain"} and not item.get("result")
                for item in run.tokens_json or []
            )
        run.status = "platform_error"
        run.result_json = {"verdict": "platform_error", "message": message, "quarantined": bool(quarantine)}
        run.finished_at, run.lease_until = now, None

    def claim_next(self):
        now = self.clock()
        with self.sessions() as db:
            # Multiple accidental worker processes still share a global admission lock.
            if db.bind.dialect.name == "postgresql":
                db.execute(text("SELECT pg_advisory_xact_lock(1128483906)"))
            expired = db.scalars(
                select(Run)
                .where(
                    Run.status == "queued",
                    Run.created_at <= now - timedelta(seconds=self.config.queue_timeout_seconds),
                )
                .with_for_update(skip_locked=True)
                .limit(100)
            )
            for run in expired:
                self._platform_error(run, "排队等待超时；代码与正式提交仍已保存。", now)
            timed_out = db.scalars(
                select(Run)
                .where(
                    Run.status.in_(("dispatching", "running")),
                    Run.started_at <= now - timedelta(seconds=self.config.task_timeout_seconds),
                )
                .with_for_update(skip_locked=True)
                .limit(100)
            )
            for run in timed_out:
                self._platform_error(run, "任务处理超过期限；代码与正式提交仍已保存。", now)
                run.attempt += 1
            db.flush()
            # A dead worker does not stop a remote sandbox. Lease expiry permits
            # recovery of that same task, never allocation of an additional slot.
            reserved = db.scalar(
                select(func.count())
                .select_from(Run)
                .where(or_(Run.status.in_(("dispatching", "running")), self.quarantined()))
            )
            candidates = db.execute(
                select(Run.id, Project.owner_id)
                .join(Project, Project.id == Run.project_id)
                .where(Run.status.in_(ACTIVE), or_(Run.lease_until.is_(None), Run.lease_until <= now))
                .order_by(sql_case((Run.status == "queued", 1), else_=0), Run.created_at, Run.id)
                .limit(200)
            ).all()
            for run_id, owner_id in candidates:
                owner = db.scalar(select(User).where(User.id == owner_id).with_for_update(skip_locked=True))
                if not owner:
                    continue
                other = db.scalar(
                    select(Run.id)
                    .join(Project, Project.id == Run.project_id)
                    .where(
                        Project.owner_id == owner_id,
                        Run.id != run_id,
                        or_(Run.status.in_(("dispatching", "running")), self.quarantined()),
                    )
                    .limit(1)
                )
                if other:
                    continue
                run = db.scalar(select(Run).where(Run.id == run_id).with_for_update(skip_locked=True))
                if not run or run.status not in ACTIVE or (run.lease_until and aware(run.lease_until) > now):
                    continue
                if run.status == "queued" and reserved >= self.concurrency:
                    continue
                run.attempt += 1
                run.started_at = run.started_at or now
                run.lease_until = now + timedelta(seconds=max(30, self.config.lease_seconds))
                run.status = (
                    "running" if any(x.get("token") for x in run.tokens_json or []) else "dispatching"
                )
                result = (run.id, run.attempt)
                db.commit()
                return result
            db.commit()
        return None

    def _mutate(self, run_id, attempt, operation):
        """Fencing applies to every token/result/lease update, including late HTTP responses."""
        with self.sessions() as db:
            run = db.scalar(select(Run).where(Run.id == run_id).with_for_update())
            now = self.clock()
            if (
                not run
                or run.attempt != attempt
                or run.status not in ACTIVE
                or not run.lease_until
                or aware(run.lease_until) <= now
            ):
                return False
            if aware(run.started_at) + timedelta(seconds=self.config.task_timeout_seconds) <= now:
                self._platform_error(run, "任务处理超过期限；代码与正式提交仍已保存。", now)
                db.commit()
                return False
            operation(run, now)
            if run.status in ACTIVE:
                run.lease_until = now + timedelta(seconds=max(30, self.config.lease_seconds))
            db.commit()
            return True

    def _fail(self, run_id, attempt, message, *, quarantine=None):
        return self._mutate(
            run_id, attempt, lambda run, now: self._platform_error(run, message, now, quarantine=quarantine)
        )

    def reconcile_quarantines(self, runner):
        """Read-only remote reconciliation. No new execution is ever dispatched."""
        with self.sessions() as db:
            rows = db.execute(
                select(Run.id, Run.attempt, Run.tokens_json)
                .where(Run.status == "platform_error", self.quarantined())
                .order_by(Run.created_at)
                .limit(100)
            ).all()
        for run_id, attempt, entries in rows:
            pending = [
                item
                for item in entries
                if item.get("state") in {"dispatching", "running", "uncertain"} and not item.get("result")
            ]
            if not pending or any(not item.get("token") for item in pending):
                continue  # Unknown POST requires explicit operator confirmation.
            confirmed = True
            for item in pending:
                try:
                    if runner.poll(item["token"]) is None:
                        confirmed = False
                except RunnerTerminalError:
                    pass
                except RunnerError:
                    confirmed = False
            if confirmed:
                with self.sessions() as db:
                    run = db.scalar(select(Run).where(Run.id == run_id).with_for_update())
                    if (
                        run
                        and run.attempt == attempt
                        and run.status == "platform_error"
                        and (run.result_json or {}).get("quarantined")
                    ):
                        run.result_json = {
                            **run.result_json,
                            "quarantined": False,
                            "remote_confirmed_at": self.clock().isoformat(),
                        }
                        db.commit()

    def release_quarantine(self, run_id, *, confirmed=False):
        if not confirmed:
            raise ValueError("必须先在隔离执行环境确认任务及其队列已停止")
        with self.sessions() as db:
            run = db.scalar(select(Run).where(Run.id == run_id).with_for_update())
            if not run or run.status != "platform_error" or not (run.result_json or {}).get("quarantined"):
                raise ValueError("未找到对应的隔离保留记录")
            run.result_json = {
                **run.result_json,
                "quarantined": False,
                "operator_confirmed_at": self.clock().isoformat(),
            }
            db.commit()

    def advance(self, run_id, attempt, runner):
        """Perform at most one external POST/GET. Safe to drive deterministically in tests."""
        captured = {}

        def prepare(run, now):
            tests = (
                deepcopy(run.test_config_json)
                if run.mode == "judge"
                else [{"id": "manual", "name": "运行", "stdin": run.stdin, "hidden": False}]
            )
            entries = deepcopy(run.tokens_json or [])
            by_case = {entry["case_id"]: entry for entry in entries}
            for index, case in enumerate(tests):
                case_id = str(case.get("id", index))
                if case_id not in by_case:
                    entry = {"case_id": case_id, "token": None, "state": "new", "dispatch_attempts": 0}
                    entries.append(entry)
                    by_case[case_id] = entry
            pending = next(
                (
                    (case, by_case[str(case.get("id", index))])
                    for index, case in enumerate(tests)
                    if by_case[str(case.get("id", index))].get("result") is None
                ),
                None,
            )
            if pending is None:
                if run.mode == "manual":
                    run.result_json = deepcopy(entries[0]["result"])
                else:
                    results = []
                    for index, case in enumerate(tests):
                        result = deepcopy(by_case[str(case.get("id", index))]["result"])
                        results.append(
                            {
                                "name": case.get("name", f"测试 {index + 1}"),
                                "hidden": bool(case.get("hidden")),
                                "stdin": case.get("stdin", ""),
                                "expected_output": case.get("expected_output", ""),
                                **result,
                            }
                        )
                    run.result_json = aggregate_results(results)
                run.status, run.finished_at, run.lease_until = "finished", now, None
                return
            case, entry = pending
            captured.update(
                snapshot=deepcopy(run.snapshot_json), case=case, mode=run.mode, entry=deepcopy(entry)
            )
            if entry["state"] == "new":
                # Persist intent before network IO. Missing token after a crash is ambiguous.
                entry.update(
                    state="dispatching",
                    dispatch_attempts=1,
                    lease_attempt=attempt,
                    dispatched_at=now.isoformat(),
                )
                run.dispatched_at = now
                run.status = "dispatching"
                captured["action"] = "submit"
            elif entry.get("token"):
                captured["action"] = "poll"
            else:
                captured["action"] = "uncertain"
                entry["state"] = "uncertain"
            run.tokens_json = entries

        if not self._mutate(run_id, attempt, prepare):
            return False
        if not captured:
            return False
        entry = captured["entry"]
        case_id = entry["case_id"]

        def edit_entry(run, change):
            entries = deepcopy(run.tokens_json)
            current = next(item for item in entries if item["case_id"] == case_id)
            change(current)
            run.tokens_json = entries

        if captured["action"] == "uncertain":
            return True  # Hold this student's slot; no untracked duplicate sandbox.
        try:
            if captured["action"] == "submit":
                token = runner.submit(captured["snapshot"], captured["case"].get("stdin", ""))

                def save_token(run, now):
                    edit_entry(run, lambda item: item.update(token=token, state="running"))
                    run.status = "running"

                return self._mutate(run_id, attempt, save_token)
            result = runner.poll(entry["token"])
            if result is None:
                return True
            policy = captured["snapshot"].get("execution_policy") or ExecutionPolicy.from_settings(self.config).snapshot()
            result = normalize_result(result, policy)
            if captured["mode"] == "judge" and result["verdict"] == "success":
                result["verdict"] = (
                    "accepted"
                    if compare_output(result.get("stdout", ""), captured["case"].get("expected_output", ""))
                    else "wrong_answer"
                )

            def save_result(run, now):
                edit_entry(
                    run,
                    lambda item: item.update(result=result, state="finished", finished_at=now.isoformat()),
                )
                if result["verdict"] == "compile_error" and run.mode == "judge":
                    # The same immutable sources and toolchain cannot compile differently per stdin.
                    entries = deepcopy(run.tokens_json)
                    for item in entries:
                        if item.get("result") is None:
                            item.update(
                                result=deepcopy(result), state="finished", skipped_after_compile_error=True
                            )
                    run.tokens_json = entries

            return self._mutate(run_id, attempt, save_result)
        except DispatchUncertain:
            return self._mutate(
                run_id, attempt, lambda run, now: edit_entry(run, lambda item: item.update(state="uncertain"))
            )
        except InvalidProject as exc:
            diagnostic = str(exc)

            def invalid_project(run, now):
                result = {"verdict": "compile_error", "compile_output": diagnostic}
                entries = deepcopy(run.tokens_json)
                for item in entries:
                    item.update(result=result, state="finished")
                run.tokens_json = entries

            return self._mutate(run_id, attempt, invalid_project)
        except RunnerDisabled as exc:
            self._fail(run_id, attempt, str(exc), quarantine=captured["action"] == "poll")
            return False
        except RunnerTerminalError:
            self._fail(run_id, attempt, "执行服务未能提供有效结果；代码与提交已保存。", quarantine=False)
            return False
        except RunnerError:
            if captured["action"] == "poll":
                # Keep a known token recoverable through transient outages until its deadline.
                return True
            self._fail(
                run_id,
                attempt,
                "执行服务配置或连接异常；代码与提交已保存，请联系教师或运维。",
                quarantine=False,
            )
            return False

    def process(self, run_id, attempt):
        runner = None
        try:
            runner = self.runner_factory()
            while not self.stop.is_set() and self.advance(run_id, attempt, runner):
                self.stop.wait(1)
        except RunnerError:
            self._fail(run_id, attempt, "执行服务尚未通过配置验证。")
        except Exception:
            logger.exception("Worker task failed: %s", run_id)
            self._fail(run_id, attempt, "平台处理任务时发生错误；代码与提交已保存。")
        finally:
            if runner is not None and hasattr(runner, "close"):
                runner.close()

    def run_forever(self):
        last_reconcile = 0.0
        with ThreadPoolExecutor(max_workers=self.concurrency, thread_name_prefix="runner") as pool:
            while not self.stop.is_set():
                if time.monotonic() - last_reconcile >= 5:
                    runner = None
                    try:
                        runner = self.runner_factory()
                        self.reconcile_quarantines(runner)
                    except RunnerError:
                        pass
                    finally:
                        if runner is not None and hasattr(runner, "close"):
                            runner.close()
                    last_reconcile = time.monotonic()
                self.futures = {key: future for key, future in self.futures.items() if not future.done()}
                while len(self.futures) < self.concurrency:
                    claimed = self.claim_next()
                    if not claimed:
                        break
                    self.futures[claimed] = pool.submit(self.process, *claimed)
                self.stop.wait(0.5)


def main():
    parser = argparse.ArgumentParser(description="CodeClassroom durable execution worker")
    parser.add_argument("--release-quarantine", metavar="RUN_ID")
    parser.add_argument("--confirm-remote-stopped", action="store_true")
    parser.add_argument("--list-quarantines", action="store_true")
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO)
    worker = ExecutionWorker()
    if args.release_quarantine:
        try:
            worker.release_quarantine(args.release_quarantine, confirmed=args.confirm_remote_stopped)
        except ValueError as exc:
            parser.error(str(exc))
        print("已记录运维确认并释放隔离保留；原任务仍为平台错误。")
        return
    if args.list_quarantines:
        with SessionLocal() as db:
            for run_id in db.scalars(select(Run.id).where(worker.quarantined())):
                print(run_id)
        return
    for sig in (signal.SIGTERM, signal.SIGINT):
        signal.signal(sig, lambda *_: worker.stop.set())
    worker.run_forever()


if __name__ == "__main__":
    main()
