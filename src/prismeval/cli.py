from __future__ import annotations

import argparse
import asyncio
import logging
import signal
from collections.abc import Sequence

from redis.asyncio import Redis

from prismeval.config import Settings
from prismeval.db.engine import create_engine, create_session_factory
from prismeval.grader.pipeline import DefaultGraderPipeline
from prismeval.runner.harbor_runner import HarborRunner
from prismeval.runner.mock_runner import MockRunner
from prismeval.runner.protocol_runner import ProtocolRunner
from prismeval.runner.registry import RunnerRegistry
from prismeval.scheduler.events import RunEventBus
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


async def _run_worker(settings: Settings, *, worker_id: str | None, enable_reaper: bool) -> None:
    loop = asyncio.get_running_loop()
    stop = asyncio.Event()
    shutdown_signals = (signal.SIGINT, signal.SIGTERM)
    for signum in shutdown_signals:
        loop.add_signal_handler(signum, stop.set)

    engine = create_engine(settings.database_url)
    try:
        async with Redis.from_url(settings.redis_url) as redis:
            registry = RunnerRegistry()
            registry.register("mock", MockRunner())
            registry.register("harbor", HarborRunner(settings=settings))
            registry.register("protocol", ProtocolRunner(settings=settings))
            session_factory = create_session_factory(engine)
            artifact_store = await asyncio.to_thread(LocalArtifactStore, settings.artifact_dir)
            worker = WorkerPool(
                settings=settings,
                store=SchedulerStore(session_factory),
                runner_lookup=registry,
                artifact_store=artifact_store,
                event_bus=RunEventBus(redis, settings.redis_key_prefix),
                rate_limiter=RedisRateLimiter(
                    redis,
                    rpm_limit=settings.llm_rpm_limit,
                    tpm_limit=settings.llm_tpm_limit,
                    key_prefix=settings.redis_key_prefix,
                ),
                grader_pipeline=DefaultGraderPipeline(session_factory, artifact_store, settings),
                worker_id=worker_id,
                enable_reaper=enable_reaper,
                trace_ingestor=DefaultTraceIngestor(session_factory, artifact_store),
            )
            await worker.run_forever(stop)
    finally:
        await engine.dispose()
        for signum in shutdown_signals:
            loop.remove_signal_handler(signum)


def main(argv: Sequence[str] | None = None) -> None:
    parser = argparse.ArgumentParser(prog="prismeval")
    commands = parser.add_subparsers(dest="command", required=True)
    worker = commands.add_parser("worker", help="Start a Trial worker pool")
    worker.add_argument("--concurrency", type=_positive_int)
    worker.add_argument("--sandbox-concurrency", type=_positive_int)
    worker.add_argument("--worker-id")
    worker.add_argument("--no-reaper", action="store_true")
    args = parser.parse_args(argv)

    overrides = {}
    if args.concurrency is not None:
        overrides["worker_concurrency"] = args.concurrency
    if args.sandbox_concurrency is not None:
        overrides["sandbox_concurrency"] = args.sandbox_concurrency
    logging.basicConfig(level=logging.INFO)
    asyncio.run(
        _run_worker(
            Settings(**overrides), worker_id=args.worker_id, enable_reaper=not args.no_reaper
        )
    )


if __name__ == "__main__":
    main()
