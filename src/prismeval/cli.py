from __future__ import annotations

import argparse
import asyncio
import json
import logging
import signal
import sys
from collections.abc import Sequence
from pathlib import Path
from uuid import UUID

from redis.asyncio import Redis
from redis.exceptions import RedisError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from prismeval.analytics.badcases import BadcaseService, PromoteBadcaseRequest, render_badcases
from prismeval.analytics.gate import ABSOLUTE_RULES, COMPARATIVE_RULES
from prismeval.analytics.metrics import validate_bootstrap_options
from prismeval.analytics.render import render_diff_report, render_gate_result, render_run_summary
from prismeval.analytics.run_data import ExportFormat, RunDataService
from prismeval.analytics.schemas import GateConfig, PassMode
from prismeval.analytics.service import AnalyticsService
from prismeval.api.schemas.dataset import DatasetCreate, DatasetResponse
from prismeval.api.schemas.eval_run import EvalRunCreate, EvalRunResponse
from prismeval.config import Settings
from prismeval.db.engine import create_engine, create_session_factory
from prismeval.db.enums import RunnerType
from prismeval.db.repositories import DatasetRepository, EvalRunRepository
from prismeval.errors import ConflictError, NotFoundError, ValidationError
from prismeval.grader.pairwise import PairwiseDiffReport, PairwiseJudgeService
from prismeval.grader.pipeline import DefaultGraderPipeline
from prismeval.runner.harbor_runner import HarborRunner
from prismeval.runner.mock_runner import MockRunner
from prismeval.runner.registry import RunnerRegistry
from prismeval.scheduler.events import RunEvent, RunEventBus
from prismeval.scheduler.fsm import TERMINAL_TRIAL_STATUSES, is_run_terminal
from prismeval.scheduler.rate_limiter import RedisRateLimiter
from prismeval.scheduler.store import SchedulerStore
from prismeval.scheduler.worker import WorkerPool
from prismeval.storage.local import LocalArtifactStore
from prismeval.tracer import DefaultTraceIngestor


def _positive_int(value: str) -> int:
    count = int(value)
    if count < 1:
        raise argparse.ArgumentTypeError("must be a positive integer")
    return count


async def _build_worker(
    settings: Settings,
    sessions: async_sessionmaker[AsyncSession],
    redis: Redis,
    store: SchedulerStore,
    events: RunEventBus,
    *,
    worker_id: str | None = None,
    enable_reaper: bool = True,
) -> WorkerPool:
    registry = RunnerRegistry()
    registry.register("mock", MockRunner())
    registry.register("harbor", HarborRunner(settings=settings))
    artifact_store = await asyncio.to_thread(LocalArtifactStore, settings.artifact_dir)
    return WorkerPool(
        settings=settings,
        store=store,
        runner_lookup=registry,
        artifact_store=artifact_store,
        event_bus=events,
        rate_limiter=RedisRateLimiter(
            redis,
            rpm_limit=settings.llm_rpm_limit,
            tpm_limit=settings.llm_tpm_limit,
            key_prefix=settings.redis_key_prefix,
        ),
        grader_pipeline=DefaultGraderPipeline(sessions, artifact_store, settings),
        worker_id=worker_id,
        enable_reaper=enable_reaper,
        trace_ingestor=DefaultTraceIngestor(sessions, artifact_store),
    )


async def _run_worker(settings: Settings, *, worker_id: str | None, enable_reaper: bool) -> None:
    loop = asyncio.get_running_loop()
    stop = asyncio.Event()
    shutdown_signals = (signal.SIGINT, signal.SIGTERM)
    for signum in shutdown_signals:
        loop.add_signal_handler(signum, stop.set)

    engine = create_engine(settings.database_url)
    try:
        async with Redis.from_url(settings.redis_url) as redis:
            sessions = create_session_factory(engine)
            worker = await _build_worker(
                settings,
                sessions,
                redis,
                SchedulerStore(sessions),
                RunEventBus(redis, settings.redis_key_prefix),
                worker_id=worker_id,
                enable_reaper=enable_reaper,
            )
            await worker.run_forever(stop)
    finally:
        await engine.dispose()
        for signum in shutdown_signals:
            loop.remove_signal_handler(signum)


def load_dataset_manifest(manifest_path: Path) -> DatasetCreate:
    try:
        body = DatasetCreate.model_validate(json.loads(manifest_path.read_text(encoding="utf-8")))
        seen = set()
        for case in body.cases:
            if case.external_id in seen:
                raise ValidationError(f"Duplicate case external_id: {case.external_id!r}")
            seen.add(case.external_id)
            harbor = case.input_payload.get("harbor")
            if not isinstance(harbor, dict):
                continue
            task = harbor.get("task")
            section = task if isinstance(task, dict) else harbor
            path = section.get("task_path")
            if not isinstance(path, str) or not path or section.get("git_url"):
                continue
            resolved = (manifest_path.resolve().parent / path).resolve()
            if not resolved.is_dir() or not (resolved / "task.toml").is_file():
                raise ValidationError(
                    f"Harbor task directory invalid for case {case.external_id!r}: {resolved}"
                )
            section["task_path"] = str(resolved)
        return body
    except (OSError, RuntimeError, ValueError) as exc:
        raise ValidationError(f"Invalid manifest {manifest_path}: {exc}") from exc


async def _import_dataset(args: argparse.Namespace, session: AsyncSession) -> int:
    body = await asyncio.to_thread(load_dataset_manifest, args.manifest_path)
    repo = DatasetRepository(session)
    try:
        dataset = await repo.create_dataset(**body.model_dump())
        created = True
    except ConflictError as conflict:
        if args.if_exists != "skip":
            raise
        try:
            dataset = await repo.get_dataset_by_name_version(body.name, body.version)
        except NotFoundError as exc:
            raise conflict from exc
        created = False
    response = DatasetResponse.model_validate(dataset)
    if args.format == "json":
        print(json.dumps({"created": created, "dataset": response.model_dump(mode="json")}))
    else:
        print(f"status: {'created' if created else 'skipped'}\ndataset_id: {response.id}")
        print(f"dataset: {response.name}:{response.version}\ncases: {response.case_count}")
    return 0


async def _resolve_dataset(session: AsyncSession, reference: str) -> UUID:
    try:
        return UUID(reference)
    except ValueError:
        name, _, version = reference.rpartition(":")
        if not name or not version:
            raise ValidationError("--dataset requires a UUID or name:version") from None
    dataset = await DatasetRepository(session).get_dataset_by_name_version(name, version)
    return dataset.id


async def _create_run(
    args: argparse.Namespace, sessions: async_sessionmaker[AsyncSession]
) -> EvalRunResponse:
    agent_config = args.agent_config
    if agent_config.startswith("@"):
        agent_config = await asyncio.to_thread(Path(agent_config[1:]).read_text, encoding="utf-8")
    case_ids = (
        [UUID(value.strip()) for value in args.case_ids.split(",")]
        if args.case_ids is not None
        else None
    )
    async with sessions() as session:
        body = EvalRunCreate(
            dataset_id=await _resolve_dataset(session, args.dataset),
            name=args.name,
            runner_type=args.runner,
            agent_name=args.agent_name,
            agent_version=args.agent_version,
            agent_config=json.loads(agent_config),
            k=args.k,
            max_attempts=args.max_attempts,
            timeout_seconds=args.timeout_seconds,
            case_ids=case_ids,
        )
        run = await EvalRunRepository(session).create_run_with_trials(**body.model_dump())
        return EvalRunResponse.model_validate(run)


async def _wait_for_run(
    run_id: UUID,
    store: SchedulerStore,
    events: RunEventBus,
    poll_interval: float,
    *,
    wait_for_trials: bool = False,
) -> None:
    last_progress: tuple[str, int] | None = None

    def report(event: RunEvent) -> bool:
        nonlocal last_progress
        completed = sum(event.counts.get(status.value, 0) for status in TERMINAL_TRIAL_STATUSES)
        progress = event.run_status, completed
        if progress != last_progress:
            print(f"{run_id} {event.run_status} {completed}/{event.total_trials}", file=sys.stderr)
            last_progress = progress
        return is_run_terminal(event.run_status) and (
            not wait_for_trials or completed == event.total_trials
        )

    async def snapshot() -> bool:
        progress = await store.get_run_progress(run_id)
        return report(RunEvent.from_progress("snapshot", progress))

    if await snapshot():
        return
    while True:
        try:
            async with events.subscribe_run_events(run_id) as subscription:
                # Catch terminal transitions committed before Redis acknowledged the subscription.
                if await snapshot():
                    return
                while True:
                    message = await subscription.get_message(
                        ignore_subscribe_messages=True, timeout=poll_interval
                    )
                    if message is not None:
                        if report(RunEvent.model_validate_json(message["data"])):
                            return
                    elif await snapshot():
                        return
        except (RedisError, OSError):
            # Database snapshots also cover failed or missed Pub/Sub deliveries.
            if await snapshot():
                return
            await asyncio.sleep(poll_interval)


async def _run_command(
    args: argparse.Namespace,
    settings: Settings,
    sessions: async_sessionmaker[AsyncSession],
) -> int:
    run = await _create_run(args, sessions)
    if not (args.wait or args.inline_worker):
        print(run.model_dump_json() if args.format == "json" else run.id)
        return 0

    store = SchedulerStore(sessions, run_id=run.id)
    async with Redis.from_url(settings.redis_url, socket_connect_timeout=5) as redis:
        events = RunEventBus(redis, settings.redis_key_prefix)
        if args.inline_worker:
            worker = await _build_worker(settings, sessions, redis, store, events)
            stop = asyncio.Event()
            async with asyncio.TaskGroup() as tasks:
                tasks.create_task(worker.run_forever(stop))
                try:
                    await _wait_for_run(
                        run.id,
                        store,
                        events,
                        settings.worker_poll_interval_seconds,
                        wait_for_trials=True,
                    )
                finally:
                    stop.set()
        else:
            await _wait_for_run(run.id, store, events, settings.worker_poll_interval_seconds)

    async with sessions() as session:
        summary = await AnalyticsService(session).get_run_summary(run.id, args.pass_mode)
    print(render_run_summary(summary, args.format))
    return 0


def _pairwise_markdown(report: PairwiseDiffReport) -> str:
    lines = [
        f"## Pairwise Judge · {report.matched_case_count} cases",
        f"Candidate wins {report.candidate_wins} · Baseline wins {report.baseline_wins} · "
        f"Ties {report.ties} · Inconsistent {report.inconsistent_count}",
        f"Consistency {report.consistency_rate:.2%} · Net win rate {report.net_win_rate:.2%}",
    ]
    for case in report.cases:
        lines.extend(
            [
                "",
                f"### {case.case_external_id} · {case.verdict}",
                f"- A/B ({case.forward.winner}) {case.forward.reason}",
                f"- B/A ({case.reversed.winner}) {case.reversed.reason}",
            ]
        )
    return "\n".join(lines)


async def _run_analytics_command(args: argparse.Namespace, settings: Settings) -> int:
    engine = create_engine(settings.database_url)
    try:
        sessions = create_session_factory(engine)
        if args.command == "import-dataset":
            async with sessions() as session:
                return await _import_dataset(args, session)
        if args.command == "run":
            return await _run_command(args, settings, sessions)
        if args.command == "export-run":
            artifacts = await asyncio.to_thread(LocalArtifactStore, settings.artifact_dir)
            async with sessions() as session:
                exported = await RunDataService(session, artifacts).export_run(
                    args.run_id, ExportFormat(args.format), args.pass_mode
                )
            output_path: Path | None = args.output
            if output_path is None and args.format == ExportFormat.ARCHIVE.value:
                output_path = Path(exported.filename)
            if output_path is not None:

                def _write_export(target: Path, data: bytes) -> None:
                    target.parent.mkdir(parents=True, exist_ok=True)
                    target.write_bytes(data)

                await asyncio.to_thread(_write_export, output_path, exported.content)
                print(f"Exported {args.format} to {output_path}")
            else:
                sys.stdout.buffer.write(exported.content)
                sys.stdout.buffer.flush()
            return 0
        if args.command == "delete-run":
            if not args.yes:
                if not sys.stdin.isatty():
                    print(
                        "prismeval delete-run: pass --yes to confirm deletion "
                        "in non-interactive mode",
                        file=sys.stderr,
                    )
                    return 2
                answer = input(
                    f"Permanently delete run {args.run_id} and its artifacts? [y/N]: "
                ).strip()
                if answer.lower() not in {"y", "yes"}:
                    print("Aborted", file=sys.stderr)
                    return 1
            artifacts = await asyncio.to_thread(LocalArtifactStore, settings.artifact_dir)
            async with sessions() as session:
                deleted = await RunDataService(session, artifacts).delete_run(args.run_id)
            if args.format == "json":
                print(deleted.model_dump_json(indent=2))
            else:
                print(
                    f"Deleted run {deleted.run_id} "
                    f"({deleted.run_name}, status={deleted.status.value})\n"
                    f"deleted_trials: {deleted.deleted_trials}\n"
                    f"deleted_artifact_files: {deleted.deleted_artifact_files}"
                )
            return 0

        if args.command == "badcases":
            async with sessions() as session:
                report = await BadcaseService(session).list_badcases(args.run_id, args.failure_tag)
            print(render_badcases(report, args.format))
            return 0
        if args.command == "promote-badcase":
            name, _, version = args.target_dataset.rpartition(":")
            if not name or not version:
                raise ValidationError("--target-dataset requires name:version")
            body = PromoteBadcaseRequest(
                target_dataset_name=name,
                target_dataset_version=version,
                external_id=args.external_id,
            )
            async with sessions() as session:
                promoted = await BadcaseService(session).promote(args.trial_id, body)
            if args.format == "json":
                print(promoted.model_dump_json(indent=2))
            else:
                action = "Created" if promoted.created else "Existing"
                print(
                    f"**{action}** {name}:{version} / {promoted.external_id} ({promoted.case_id})"
                )
            return 0
        if args.command == "pairwise-diff":
            artifacts = await asyncio.to_thread(LocalArtifactStore, settings.artifact_dir)
            pipeline = DefaultGraderPipeline(sessions, artifacts, settings)
            judge = PairwiseJudgeService(settings, pipeline.load_context)
            async with sessions() as session:
                result = await AnalyticsService(session).pairwise_diff(
                    judge,
                    args.baseline_run_id,
                    args.candidate_run_id,
                    rubric=args.rubric,
                    model=args.model,
                    concurrency=args.concurrency,
                )
            print(
                result.model_dump_json(indent=2)
                if args.format == "json"
                else _pairwise_markdown(result)
            )
            return 0

        validate_bootstrap_options(args.bootstrap_samples, args.confidence)
        options = {
            "bootstrap_samples": args.bootstrap_samples,
            "confidence": args.confidence,
            "seed": args.seed,
        }
        async with sessions() as session:
            service = AnalyticsService(session)
            if args.command == "diff":
                report = await service.get_run_diff(
                    args.baseline_run_id, args.candidate_run_id, args.pass_mode, **options
                )
                print(render_diff_report(report, args.format))
                return 0
            rules = GateConfig(
                allow_incomplete=args.allow_incomplete,
                require_significant_drop=args.require_significant_drop,
                **{name: getattr(args, name) for name in (*ABSOLUTE_RULES, *COMPARATIVE_RULES)},
            )
            result = await service.evaluate_gate(
                args.candidate,
                rules,
                baseline_run_id=args.baseline,
                pass_mode=args.pass_mode,
                **options,
            )
            print(render_gate_result(result, args.format))
            return 0 if result.passed else 1
    finally:
        await engine.dispose()


def _add_concurrency_options(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--concurrency", type=_positive_int)
    parser.add_argument("--sandbox-concurrency", type=_positive_int)


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="prismeval")
    commands = parser.add_subparsers(dest="command", required=True)
    importer = commands.add_parser("import-dataset", help="Import a dataset manifest")
    importer.add_argument("manifest_path", type=Path)
    importer.add_argument("--if-exists", choices=("error", "skip"), default="error")
    importer.add_argument("--format", choices=("table", "json"), default="table")
    worker = commands.add_parser("worker", help="Start a Trial worker pool")
    _add_concurrency_options(worker)
    worker.add_argument("--worker-id")
    worker.add_argument("--no-reaper", action="store_true")

    run = commands.add_parser("run", help="Create and optionally execute a Run")
    run.add_argument("--dataset", required=True)
    run.add_argument("--name", required=True)
    run.add_argument("--runner", type=RunnerType, choices=list(RunnerType), required=True)
    run.add_argument("--agent-name", required=True)
    run.add_argument("--agent-version", required=True)
    run.add_argument("--agent-config", default="{}")
    run.add_argument("--k", type=_positive_int, default=1)
    run.add_argument("--max-attempts", type=_positive_int, default=3)
    run.add_argument("--timeout-seconds", type=_positive_int, default=300)
    run.add_argument("--case-ids")
    run.add_argument("--wait", action="store_true")
    run.add_argument("--inline-worker", action="store_true")
    _add_concurrency_options(run)

    exporter = commands.add_parser("export-run", help="Export run data as JSON, CSV, or tar.gz")
    exporter.add_argument("run_id", type=UUID)
    exporter.add_argument(
        "--format",
        choices=("json", "csv", "archive"),
        default="json",
    )
    exporter.add_argument(
        "--pass-mode",
        type=PassMode,
        choices=list(PassMode),
        default=PassMode.OVERALL,
    )
    exporter.add_argument("-o", "--output", type=Path)

    deleter = commands.add_parser(
        "delete-run", help="Delete a terminal run and its stored artifacts"
    )
    deleter.add_argument("run_id", type=UUID)
    deleter.add_argument("-y", "--yes", action="store_true", help="Skip confirmation prompt")
    deleter.add_argument("--format", choices=("table", "json"), default="table")

    badcases = commands.add_parser("badcases", help="Group failed trials by failure tag")
    badcases.add_argument("run_id", type=UUID)
    badcases.add_argument("--failure-tag")
    badcases.add_argument("--format", choices=("table", "markdown", "json"), default="table")
    promote = commands.add_parser(
        "promote-badcase", help="Add a failed case to a regression dataset"
    )
    promote.add_argument("trial_id", type=UUID)
    promote.add_argument("--target-dataset", required=True)
    promote.add_argument("--external-id")
    promote.add_argument("--format", choices=("markdown", "json"), default="json")
    pairwise = commands.add_parser("pairwise-diff", help="Judge matched trials in both orders")
    pairwise.add_argument("baseline_run_id", type=UUID)
    pairwise.add_argument("candidate_run_id", type=UUID)
    pairwise.add_argument("--rubric", required=True)
    pairwise.add_argument("--model")
    pairwise.add_argument("--concurrency", type=_positive_int, default=4)
    pairwise.add_argument("--format", choices=("markdown", "json"), default="markdown")

    diff = commands.add_parser("diff", help="Compare two Runs")
    diff.add_argument("baseline_run_id", type=UUID)
    diff.add_argument("candidate_run_id", type=UUID)
    gate = commands.add_parser("gate", help="Check a Run against CI thresholds")
    gate.add_argument("--candidate", type=UUID, required=True)
    gate.add_argument("--baseline", type=UUID)
    gate.add_argument("--allow-incomplete", action="store_true")
    gate.add_argument("--require-significant-drop", action="store_true")
    for name in (*ABSOLUTE_RULES, *COMPARATIVE_RULES):
        threshold_type = (
            int
            if name in {"max_safety_violations", "max_regressions", "max_new_safety_violations"}
            else float
        )
        gate.add_argument(f"--{name.replace('_', '-')}", type=threshold_type)

    for command in (run, diff, gate):
        command.add_argument(
            "--pass-mode", type=PassMode, choices=list(PassMode), default=PassMode.OVERALL
        )
        command.add_argument("--format", choices=("table", "json", "markdown"), default="table")
    for command in (diff, gate):
        command.add_argument("--bootstrap-samples", type=int, default=2000)
        command.add_argument("--confidence", type=float, default=0.95)
        command.add_argument("--seed", type=int, default=42)
    return parser


def _settings(args: argparse.Namespace) -> Settings:
    overrides = {}
    if getattr(args, "concurrency", None) is not None:
        overrides["worker_concurrency"] = args.concurrency
    if getattr(args, "sandbox_concurrency", None) is not None:
        overrides["sandbox_concurrency"] = args.sandbox_concurrency
    return Settings(**overrides)


def main(argv: Sequence[str] | None = None) -> int:
    try:
        args = _parser().parse_args(argv)
    except SystemExit as exc:
        return int(exc.code)

    logging.basicConfig(level=logging.INFO, stream=sys.stderr)
    if args.command == "worker":
        asyncio.run(
            _run_worker(_settings(args), worker_id=args.worker_id, enable_reaper=not args.no_reaper)
        )
        return 0

    try:
        return asyncio.run(_run_analytics_command(args, _settings(args)))
    except KeyboardInterrupt:
        print("Interrupted", file=sys.stderr)
    except Exception as exc:
        print(f"prismeval {args.command}: {exc}", file=sys.stderr)
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
