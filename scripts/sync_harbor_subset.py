"""Export selected Harbor tasks and import their local manifest into PrismEval."""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import shutil
import tempfile
import tomllib
from collections import defaultdict
from pathlib import Path
from typing import Any, Self

from pydantic import BaseModel, Field, model_validator

from prismeval import cli
from prismeval.errors import ValidationError

DEFAULT_SUBSET = Path(__file__).resolve().parents[1] / "benchmarks/swebench-verified-12/subset.json"


class SubsetSource(BaseModel):
    harbor_dataset: str | None = None
    git_url: str | None = None
    git_commit_id: str | None = None
    task_prefix: str | None = None

    @model_validator(mode="after")
    def validate_source(self) -> Self:
        if self.git_url and not self.task_prefix:
            raise ValueError("git_url requires task_prefix")
        if not self.git_url and not self.harbor_dataset:
            raise ValueError("Provide git_url or harbor_dataset")
        return self


class SubsetCase(BaseModel):
    external_id: str = Field(min_length=1, pattern=r"^[^/\\]+$")
    remote_task_name: str | None = Field(default=None, min_length=1, pattern=r"^[^/\\]+$")
    source_ref: str | None = None
    local_task_path: str | None = None
    title: str | None = None
    tags: list[str] = Field(default_factory=list)
    grader_config: dict[str, Any] = Field(default_factory=dict)

    @model_validator(mode="after")
    def validate_location(self) -> Self:
        if self.local_task_path and self.source_ref:
            raise ValueError(f"{self.external_id}: local_task_path and source_ref are exclusive")
        return self


class SubsetSpec(BaseModel):
    name: str
    version: str
    description: str | None = None
    source: SubsetSource | None = None
    sources: dict[str, SubsetSource] = Field(default_factory=dict)
    default_grader_config: dict[str, Any] = Field(default_factory=dict)
    cases: list[SubsetCase] = Field(min_length=1)

    @model_validator(mode="after")
    def validate_ids(self) -> Self:
        ids = {case.external_id for case in self.cases}
        if ids & {".", ".."} or len(ids) != len(self.cases):
            raise ValueError("Each external_id must be a unique task directory name")
        for case in self.cases:
            if case.local_task_path:
                continue
            if case.source_ref is not None:
                if case.source_ref not in self.sources:
                    raise ValueError(f"{case.external_id}: unknown source_ref '{case.source_ref}'")
            elif self.source is None:
                raise ValueError(
                    f"{case.external_id}: provide local_task_path, source_ref, or top-level source"
                )
        return self

    def resolve_source(self, case: SubsetCase) -> SubsetSource | None:
        if case.local_task_path:
            return None
        if case.source_ref is not None:
            return self.sources[case.source_ref]
        return self.source


def load_subset_spec(path: Path) -> SubsetSpec:
    return SubsetSpec.model_validate_json(path.read_bytes())


def validate_harbor_task_dir(task_dir: Path) -> dict[str, Any]:
    for name in ("task.toml", "instruction.md", "environment/Dockerfile", "tests/test.sh"):
        if not (task_dir / name).is_file():
            raise ValueError(f"Missing required file {task_dir / name}")
    config = tomllib.loads((task_dir / "task.toml").read_text(encoding="utf-8"))
    if config.get("steps"):
        raise ValueError(f"Multi-step task unsupported: {task_dir}")
    for section in ("environment", "agent", "verifier"):
        if config.get(section, {}).get("network_mode", "public") != "public":
            raise ValueError(f"{task_dir}: {section}.network_mode must be public")
    return config


def _merge(defaults: dict[str, Any], overrides: dict[str, Any]) -> dict[str, Any]:
    result = defaults.copy()
    for key, value in overrides.items():
        if isinstance(value, dict) and isinstance(result.get(key), dict):
            value = _merge(result[key], value)
        result[key] = value
    return result


def _resolve_case_dir(case: SubsetCase, tasks_dir: Path, subset_dir: Path | None) -> Path:
    if case.local_task_path:
        base = subset_dir if subset_dir is not None else tasks_dir.parent
        return (base / case.local_task_path).resolve()
    return (tasks_dir / case.external_id).resolve()


def build_manifest(
    spec: SubsetSpec,
    tasks_dir: Path,
    manifest_dir: Path,
    *,
    selected_ids: set[str] | None = None,
    subset_dir: Path | None = None,
    dataset_name: str | None = None,
) -> dict[str, Any]:
    cases = []
    for case in spec.cases:
        if selected_ids is not None and case.external_id not in selected_ids:
            continue
        task = _resolve_case_dir(case, tasks_dir, subset_dir)
        config = validate_harbor_task_dir(task)
        prompt = (task / "instruction.md").read_text(encoding="utf-8")
        if not prompt.strip():
            raise ValueError(f"Empty instruction for {case.external_id}")
        try:
            path = os.path.relpath(task, manifest_dir.resolve())
        except ValueError:
            path = str(task)
        tags = config.get("metadata", {}).get("tags", [])
        cases.append(
            {
                "external_id": case.external_id,
                "title": case.title or prompt.strip().splitlines()[0][:256],
                "prompt": prompt,
                "tags": list(dict.fromkeys([*case.tags, *tags])),
                "grader_config": _merge(spec.default_grader_config, case.grader_config),
                "input_payload": {"harbor": {"task_path": path}},
            }
        )
    header = spec.model_dump(include={"name", "version", "description"})
    if dataset_name is not None:
        header["name"] = dataset_name
    return {**header, "cases": cases}


def _git_task_path(task_prefix: str, remote_name: str) -> Path:
    cleaned = task_prefix.strip().strip("/")
    if not cleaned or cleaned == ".":
        return Path(remote_name)
    return Path(cleaned) / remote_name


async def _download_group(
    source: SubsetSource,
    items: list[tuple[str, str]],
    output: Path,
    overwrite: bool,
) -> None:
    """Download `(external_id, remote_name)` pairs from one `SubsetSource`."""
    from harbor.models.task.id import GitTaskId
    from harbor.registry.client.factory import RegistryClientFactory
    from harbor.tasks.client import TaskClient

    same_name = [(ext, rem) for ext, rem in items if ext == rem]
    renamed = [(ext, rem) for ext, rem in items if ext != rem]

    async def build_task_ids(names: list[str]) -> list[Any]:
        if source.git_url and source.task_prefix:
            return [
                GitTaskId(
                    git_url=source.git_url,
                    git_commit_id=source.git_commit_id,
                    path=_git_task_path(source.task_prefix, name),
                )
                for name in names
            ]
        registry = RegistryClientFactory.create()
        metadata = await registry.get_dataset_metadata(source.harbor_dataset)
        by_name = {task.get_name().split("/")[-1]: task for task in metadata.task_ids}
        if missing := set(names) - by_name.keys():
            raise ValueError(f"Tasks missing from registry: {sorted(missing)}")
        return [by_name[name] for name in names]

    async with asyncio.timeout(600):
        client = TaskClient()
        if same_name:
            tasks = await build_task_ids([rem for _, rem in same_name])
            await client.download_tasks(tasks, output_dir=output, overwrite=overwrite, export=True)
        if renamed:
            with tempfile.TemporaryDirectory(prefix="harbor-sync-", dir=output) as tmp:
                tmp_dir = Path(tmp)
                tasks = await build_task_ids([rem for _, rem in renamed])
                await client.download_tasks(tasks, output_dir=tmp_dir, overwrite=True, export=True)
                for ext, rem in renamed:
                    src = tmp_dir / rem
                    dst = output / ext
                    if not src.is_dir():
                        raise ValueError(f"Downloaded task directory missing: {rem}")
                    if dst.exists():
                        shutil.rmtree(dst)
                    shutil.move(str(src), str(dst))


async def _download_cases(
    spec: SubsetSpec,
    cases: list[SubsetCase],
    output: Path,
    overwrite: bool,
) -> None:
    grouped: dict[str, tuple[SubsetSource, list[tuple[str, str]]]] = {}
    for case in cases:
        source = spec.resolve_source(case)
        if source is None:
            continue
        key = source.model_dump_json()
        if key not in grouped:
            grouped[key] = (source, [])
        grouped[key][1].append((case.external_id, case.remote_task_name or case.external_id))
    for source, items in grouped.values():
        await _download_group(source, items, output, overwrite)


def _write_and_import(
    spec: SubsetSpec,
    tasks_dir: Path,
    manifest_path: Path,
    *,
    selected_ids: set[str],
    subset_dir: Path,
    dataset_name: str,
    no_import: bool,
    if_exists: str,
    downloaded: int,
) -> int:
    body = build_manifest(
        spec,
        tasks_dir,
        manifest_path.parent,
        selected_ids=selected_ids,
        subset_dir=subset_dir,
        dataset_name=dataset_name,
    )
    manifest_path.parent.mkdir(parents=True, exist_ok=True)
    manifest_path.write_text(
        json.dumps(body, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
    )
    cli.load_dataset_manifest(manifest_path)
    print(
        f"synced {dataset_name}:{spec.version} (cases={len(selected_ids)}, "
        f"downloaded={downloaded}, manifest={manifest_path})",
        flush=True,
    )
    if no_import:
        return 0
    return cli.main(["import-dataset", str(manifest_path), "--if-exists", if_exists])


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--subset", type=Path, default=DEFAULT_SUBSET)
    parser.add_argument("--tasks-dir", type=Path)
    parser.add_argument("--manifest-out", type=Path)
    parser.add_argument("--cases")
    parser.add_argument("--tag")
    parser.add_argument("--dataset-name")
    parser.add_argument("--emit-splits", action="store_true")
    parser.add_argument("--overwrite", action="store_true")
    parser.add_argument("--no-import", action="store_true")
    parser.add_argument("--if-exists", choices=["skip", "fail"], default="skip")
    args = parser.parse_args(argv)
    subset_dir = args.subset.resolve().parent
    tasks = args.tasks_dir or subset_dir / "tasks"
    manifest = args.manifest_out or subset_dir / "manifest.json"
    try:
        spec = load_subset_spec(args.subset)
        all_ids = {case.external_id for case in spec.cases}
        selected = set(all_ids)
        if args.cases is not None:
            requested = {name.strip() for name in args.cases.split(",") if name.strip()}
            if unknown := requested - all_ids:
                raise ValueError(f"Unknown case IDs: {sorted(unknown)}")
            selected &= requested
        if args.tag is not None:
            tagged = {case.external_id for case in spec.cases if args.tag in case.tags}
            if not tagged:
                raise ValueError(f"No cases match tag: {args.tag}")
            selected &= tagged
        if not selected:
            raise ValueError("Selection matched zero cases")
        selected_cases = [case for case in spec.cases if case.external_id in selected]
        missing_cases = [
            case
            for case in selected_cases
            if not case.local_task_path
            and (args.overwrite or not (tasks / case.external_id).is_dir())
        ]
        if missing_cases:
            tasks.mkdir(parents=True, exist_ok=True)
            asyncio.run(_download_cases(spec, missing_cases, tasks, args.overwrite))

        targets: list[tuple[str, Path, set[str]]] = [
            (args.dataset_name or spec.name, manifest, selected)
        ]
        if args.emit_splits:
            by_split: dict[str, set[str]] = defaultdict(set)
            for case in selected_cases:
                for tag in case.tags:
                    if tag.startswith("split:"):
                        by_split[tag.removeprefix("split:")].add(case.external_id)
            for split_name in sorted(by_split):
                targets.append(
                    (
                        f"{args.dataset_name or spec.name}-{split_name}",
                        manifest.parent / f"manifest-{split_name}.json",
                        by_split[split_name],
                    )
                )

        exit_code = 0
        for index, (ds_name, out_path, ids) in enumerate(targets):
            code = _write_and_import(
                spec,
                tasks,
                out_path,
                selected_ids=ids,
                subset_dir=subset_dir,
                dataset_name=ds_name,
                no_import=args.no_import,
                if_exists=args.if_exists,
                downloaded=len(missing_cases) if index == 0 else 0,
            )
            if code != 0:
                exit_code = code
        return exit_code
    except (ValueError, ValidationError, OSError, RuntimeError) as error:
        parser.error(str(error))


if __name__ == "__main__":
    raise SystemExit(main())
