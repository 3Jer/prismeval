"""Export selected Harbor tasks and import their local manifest into PrismEval."""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import tomllib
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
    title: str | None = None
    tags: list[str] = Field(default_factory=list)
    grader_config: dict[str, Any] = Field(default_factory=dict)


class SubsetSpec(BaseModel):
    name: str
    version: str
    description: str | None = None
    source: SubsetSource
    default_grader_config: dict[str, Any] = Field(default_factory=dict)
    cases: list[SubsetCase] = Field(min_length=1)

    @model_validator(mode="after")
    def validate_ids(self) -> Self:
        ids = {case.external_id for case in self.cases}
        if ids & {".", ".."} or len(ids) != len(self.cases):
            raise ValueError("Each external_id must be a unique task directory name")
        return self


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


def build_manifest(
    spec: SubsetSpec, tasks_dir: Path, manifest_dir: Path, *, selected_ids: set[str] | None = None
) -> dict[str, Any]:
    cases = []
    for case in spec.cases:
        if selected_ids is not None and case.external_id not in selected_ids:
            continue
        task = (tasks_dir / case.external_id).resolve()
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
    return {**spec.model_dump(include={"name", "version", "description"}), "cases": cases}


async def _download(source: SubsetSource, ids: list[str], output: Path, overwrite: bool) -> None:
    from harbor.models.task.id import GitTaskId
    from harbor.registry.client.factory import RegistryClientFactory
    from harbor.tasks.client import TaskClient

    async with asyncio.timeout(600):
        if source.git_url and source.task_prefix:
            tasks = [
                GitTaskId(
                    git_url=source.git_url,
                    git_commit_id=source.git_commit_id,
                    path=Path(source.task_prefix) / name,
                )
                for name in ids
            ]
        else:
            registry = RegistryClientFactory.create()
            metadata = await registry.get_dataset_metadata(source.harbor_dataset)
            by_name = {task.get_name().split("/")[-1]: task for task in metadata.task_ids}
            if missing := set(ids) - by_name.keys():
                raise ValueError(f"Tasks missing from registry: {sorted(missing)}")
            tasks = [by_name[name] for name in ids]
        await TaskClient().download_tasks(
            tasks, output_dir=output, overwrite=overwrite, export=True
        )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--subset", type=Path, default=DEFAULT_SUBSET)
    parser.add_argument("--tasks-dir", type=Path)
    parser.add_argument("--manifest-out", type=Path)
    parser.add_argument("--cases")
    parser.add_argument("--overwrite", action="store_true")
    parser.add_argument("--no-import", action="store_true")
    parser.add_argument("--if-exists", choices=["skip", "fail"], default="skip")
    args = parser.parse_args(argv)
    tasks = args.tasks_dir or args.subset.parent / "tasks"
    manifest = args.manifest_out or args.subset.parent / "manifest.json"
    try:
        spec = load_subset_spec(args.subset)
        selected = {case.external_id for case in spec.cases}
        if args.cases is not None:
            requested = {name.strip() for name in args.cases.split(",")}
            if unknown := requested - selected:
                raise ValueError(f"Unknown case IDs: {sorted(unknown)}")
            selected = requested
        missing = sorted(name for name in selected if args.overwrite or not (tasks / name).is_dir())
        if missing:
            tasks.mkdir(parents=True, exist_ok=True)
            asyncio.run(_download(spec.source, missing, tasks, args.overwrite))
        body = build_manifest(spec, tasks, manifest.parent, selected_ids=selected)
        manifest.parent.mkdir(parents=True, exist_ok=True)
        manifest.write_text(json.dumps(body, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        cli.load_dataset_manifest(manifest)
    except (ValueError, ValidationError, OSError, RuntimeError) as error:
        parser.error(str(error))
    print(
        f"synced {spec.name}:{spec.version} (cases={len(selected)}, "
        f"downloaded={len(missing)}, manifest={manifest})",
        flush=True,
    )
    if args.no_import:
        return 0
    return cli.main(["import-dataset", str(manifest), "--if-exists", args.if_exists])


if __name__ == "__main__":
    raise SystemExit(main())
