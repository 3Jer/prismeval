from __future__ import annotations

import asyncio
from collections import defaultdict
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import load_only

from prismeval.db.models import Case, Dataset, EvalRun, GradeResult, Trial
from prismeval.errors import NotFoundError, ValidationError
from prismeval.grader.base import GradeRecord
from prismeval.grader.pairwise import PairwiseDiffReport, PairwiseJudgeService, TrialPair

from .diff import compute_run_diff, match_cases, representative_trial
from .gate import evaluate_gate
from .metrics import summarize_run_data
from .schemas import GateConfig, GateResult, PassMode, RunDiffReport, RunSummary


class AnalyticsService:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def get_run_summary(
        self, run_id: UUID, pass_mode: PassMode = PassMode.OVERALL
    ) -> RunSummary:
        # With a fresh session, read all three result sets from the same snapshot.
        # A caller that already opened a transaction controls its isolation level.
        if not self._session.in_transaction():
            await self._session.connection(execution_options={"isolation_level": "REPEATABLE READ"})
        row = (
            await self._session.execute(
                select(EvalRun, Dataset)
                .join(Dataset, EvalRun.dataset_id == Dataset.id)
                .where(EvalRun.id == run_id)
                .options(
                    load_only(
                        EvalRun.id,
                        EvalRun.name,
                        EvalRun.status,
                        EvalRun.runner_type,
                        EvalRun.agent_name,
                        EvalRun.agent_version,
                        EvalRun.k,
                        EvalRun.started_at,
                        EvalRun.completed_at,
                        EvalRun.created_at,
                        raiseload=True,
                    ),
                    load_only(Dataset.id, Dataset.name, Dataset.version, raiseload=True),
                )
                .execution_options(populate_existing=True)
            )
        ).one_or_none()
        if row is None:
            raise NotFoundError(f"Run {run_id} not found")

        run, dataset = row
        trials = await self._session.execute(
            select(Case, Trial)
            .join(Trial, Trial.case_id == Case.id)
            .where(Trial.run_id == run_id)
            .options(
                load_only(Case.id, Case.external_id, Case.title, Case.tags, raiseload=True),
                load_only(
                    Trial.id,
                    Trial.sample_index,
                    Trial.status,
                    Trial.attempt,
                    Trial.duration_ms,
                    Trial.input_tokens,
                    Trial.output_tokens,
                    Trial.cache_read_tokens,
                    Trial.cost_usd,
                    Trial.turn_count,
                    Trial.error_type,
                    raiseload=True,
                ),
            )
            .execution_options(populate_existing=True)
        )
        grades = await self._session.scalars(
            select(GradeResult)
            .join(Trial, GradeResult.trial_id == Trial.id)
            .where(Trial.run_id == run_id)
            .execution_options(populate_existing=True)
        )
        grades_by_trial: dict[UUID, list[GradeRecord]] = defaultdict(list)
        for grade in grades:
            grades_by_trial[grade.trial_id].append(GradeRecord.model_validate(grade))

        return summarize_run_data(
            run, dataset, [(case, trial) for case, trial in trials], grades_by_trial, pass_mode
        )

    async def get_run_diff(
        self,
        baseline_run_id: UUID,
        candidate_run_id: UUID,
        pass_mode: PassMode = PassMode.OVERALL,
        *,
        bootstrap_samples: int = 2000,
        confidence: float = 0.95,
        seed: int = 42,
    ) -> RunDiffReport:
        baseline = await self.get_run_summary(baseline_run_id, pass_mode)
        candidate = (
            baseline
            if baseline_run_id == candidate_run_id
            else await self.get_run_summary(candidate_run_id, pass_mode)
        )
        return await asyncio.to_thread(
            compute_run_diff,
            baseline,
            candidate,
            bootstrap_samples=bootstrap_samples,
            confidence=confidence,
            seed=seed,
        )

    async def evaluate_gate(
        self,
        candidate_run_id: UUID,
        rules: GateConfig,
        *,
        baseline_run_id: UUID | None = None,
        pass_mode: PassMode = PassMode.OVERALL,
        bootstrap_samples: int = 2000,
        confidence: float = 0.95,
        seed: int = 42,
    ) -> GateResult:
        candidate = await self.get_run_summary(candidate_run_id, pass_mode)
        baseline = None
        if baseline_run_id is not None:
            baseline = (
                candidate
                if candidate_run_id == baseline_run_id
                else await self.get_run_summary(baseline_run_id, pass_mode)
            )
        return await asyncio.to_thread(
            evaluate_gate,
            candidate,
            rules,
            baseline=baseline,
            bootstrap_samples=bootstrap_samples,
            confidence=confidence,
            seed=seed,
        )

    async def pairwise_diff(
        self,
        judge: PairwiseJudgeService,
        baseline_run_id: UUID,
        candidate_run_id: UUID,
        *,
        rubric: str,
        model: str | None = None,
        concurrency: int = 4,
    ) -> PairwiseDiffReport:
        baseline = await self.get_run_summary(baseline_run_id)
        candidate = await self.get_run_summary(candidate_run_id)
        pairs = []
        for left, right in match_cases(baseline, candidate):
            a, b = representative_trial(left), representative_trial(right)
            if a is None or b is None:
                raise ValidationError("Cannot compare a case without representative trials")
            pairs.append(
                TrialPair(
                    case_external_id=left.case_external_id,
                    baseline_trial_id=a,
                    candidate_trial_id=b,
                )
            )
        return await judge.compare(pairs, rubric=rubric, model=model, concurrency=concurrency)
