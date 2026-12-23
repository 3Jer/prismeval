from __future__ import annotations

import asyncio
from pathlib import Path

import pytest


@pytest.fixture
def store(tmp_path: Path):
    from prismeval.storage.local import LocalArtifactStore

    return LocalArtifactStore(tmp_path / "artifacts")


async def test_bytes_and_json_round_trip(store) -> None:
    assert await store.put_bytes("run/bytes", b"\x00\xff") == "run/bytes"
    assert await store.get_bytes("run/bytes") == b"\x00\xff"
    assert await store.put_json("run/data.json", {"结果": [1, True]}) == "run/data.json"
    assert await store.get_json("run/data.json") == {"结果": [1, True]}


async def test_overwrite_replaces_file_atomically(store, tmp_path: Path) -> None:
    await store.put_bytes("value", b"original")
    with (tmp_path / "artifacts/value").open("rb") as original:
        await store.put_bytes("value", b"new")
        assert original.read() == b"original"
    assert await store.get_bytes("value") == b"new"


async def test_jsonl_concurrent_appends_return_exact_references(store) -> None:
    records = [{"index": n, "text": "测试"} for n in range(12)]
    refs = await asyncio.gather(*(store.append_jsonl("log.jsonl", row) for row in records))
    assert set(refs) == {f"log.jsonl#L{n}" for n in range(1, 13)}
    assert [await store.read_jsonl_line(ref) for ref in refs] == records
    assert await store.read_jsonl("log.jsonl") == [
        await store.read_jsonl_line(f"log.jsonl#L{n}") for n in range(1, 13)
    ]


async def test_jsonl_line_read_stops_at_requested_line(store) -> None:
    await store.put_bytes("partial.jsonl", b'{"first": true}\ninvalid later line\n')
    assert await store.read_jsonl_line("partial.jsonl#L1") == {"first": True}


async def test_jsonl_missing_file_or_line(store) -> None:
    from prismeval.errors import ArtifactNotFoundError

    with pytest.raises(ArtifactNotFoundError):
        await store.read_jsonl_line("missing.jsonl#L1")
    assert await store.append_jsonl("log.jsonl", {}) == "log.jsonl#L1"
    with pytest.raises(ArtifactNotFoundError):
        await store.read_jsonl_line("log.jsonl#L2")


@pytest.mark.parametrize(
    "key", ["", "../x", "/etc/passwd", "a/../../b", "a\\b", "a\x00b", "a//b", "a/./b", "a/"]
)
async def test_rejects_invalid_keys(store, key: str) -> None:
    from prismeval.errors import ArtifactPathError

    with pytest.raises(ArtifactPathError):
        await store.put_bytes(key, b"unsafe")
    with pytest.raises(ArtifactPathError):
        await store.exists(key)


async def test_rejects_symlink_escape(store, tmp_path: Path) -> None:
    from prismeval.errors import ArtifactPathError

    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "secret").write_bytes(b"outside")
    root = tmp_path / "artifacts"
    (root / "link").symlink_to(outside, target_is_directory=True)
    (root / "file-link").symlink_to(outside / "secret")
    for key in ("link/secret", "file-link"):
        with pytest.raises(ArtifactPathError):
            await store.get_bytes(key)
        with pytest.raises(ArtifactPathError):
            await store.put_bytes(key, b"unsafe")
        with pytest.raises(ArtifactPathError):
            await store.delete(key)
    assert (outside / "secret").read_bytes() == b"outside"


async def test_exists_and_idempotent_delete(store) -> None:
    from prismeval.errors import ArtifactNotFoundError

    assert not await store.exists("nested/key")
    await store.put_bytes("nested/key", b"data")
    assert await store.exists("nested/key")
    await store.delete("nested/key")
    await store.delete("nested/key")
    assert not await store.exists("nested/key")
    with pytest.raises(ArtifactNotFoundError):
        await store.get_bytes("nested/key")


@pytest.mark.parametrize("ref", ["log", "#L1", "log#L0", "log#L-1", "log#L1x", "log#L١"])
def test_jsonl_ref_rejects_invalid_line_numbers(ref: str) -> None:
    from prismeval.errors import ArtifactPathError
    from prismeval.storage.base import parse_jsonl_ref

    with pytest.raises(ArtifactPathError):
        parse_jsonl_ref(ref)


async def test_list_keys_and_delete_prefix(store, tmp_path: Path) -> None:
    assert await store.list_keys("runs/missing") == []
    assert await store.delete_prefix("runs/missing") == 0

    await store.put_bytes("runs/r1/trials/t2/attempt_1/events.jsonl", b"{}\n")
    await store.put_bytes("runs/r1/trials/t1/attempt_1/execution.json", b"{}")
    await store.put_bytes("runs/r2/trials/t3/attempt_1/execution.json", b"{}")

    assert await store.list_keys("runs/r1") == [
        "runs/r1/trials/t1/attempt_1/execution.json",
        "runs/r1/trials/t2/attempt_1/events.jsonl",
    ]
    assert await store.list_keys("runs/r1/trials/t1/attempt_1/execution.json") == [
        "runs/r1/trials/t1/attempt_1/execution.json"
    ]

    deleted = await store.delete_prefix("runs/r1")
    assert deleted == 2
    assert await store.list_keys("runs/r1") == []
    assert not (tmp_path / "artifacts/runs/r1").exists()
    assert await store.list_keys("runs/r2") == ["runs/r2/trials/t3/attempt_1/execution.json"]
    assert await store.delete_prefix("runs/r1") == 0


async def test_list_keys_and_delete_prefix_reject_symlinks_and_bad_prefixes(
    store, tmp_path: Path
) -> None:
    from prismeval.errors import ArtifactPathError

    for bad in ("", "../x", "/etc", "runs/r1/"):
        with pytest.raises(ArtifactPathError):
            await store.list_keys(bad)
        with pytest.raises(ArtifactPathError):
            await store.delete_prefix(bad)

    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "secret.txt").write_bytes(b"keep")
    root = tmp_path / "artifacts"
    (root / "runs" / "r-link").mkdir(parents=True)
    (root / "runs" / "r-link" / "escape").symlink_to(outside, target_is_directory=True)

    with pytest.raises(ArtifactPathError):
        await store.list_keys("runs/r-link")
    with pytest.raises(ArtifactPathError):
        await store.delete_prefix("runs/r-link")
    assert (outside / "secret.txt").read_bytes() == b"keep"
