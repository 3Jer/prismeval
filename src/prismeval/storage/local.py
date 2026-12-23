from __future__ import annotations

import asyncio
import errno
import fcntl
import json
import os
import stat
from collections.abc import Iterator
from contextlib import contextmanager, suppress
from pathlib import Path
from typing import Any, BinaryIO
from uuid import uuid4
from weakref import WeakValueDictionary

from prismeval.errors import ArtifactNotFoundError, ArtifactPathError, StorageError

from .base import parse_jsonl_ref

_DIRECTORY_FLAGS = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW


class LocalArtifactStore:
    def __init__(self, root_dir: Path) -> None:
        root_dir.mkdir(parents=True, exist_ok=True)
        self._root = root_dir.resolve()
        self._append_locks: WeakValueDictionary[Path, asyncio.Lock] = WeakValueDictionary()

    def _resolve_key(self, key: str) -> Path:
        if "\\" in key or "\x00" in key or any(part in {"", ".", ".."} for part in key.split("/")):
            raise ArtifactPathError(f"Invalid artifact key: {key!r}")
        try:
            target = (self._root / key).resolve()
        except (OSError, RuntimeError) as exc:
            raise ArtifactPathError(f"Cannot resolve artifact key: {key!r}") from exc
        if target == self._root or not target.is_relative_to(self._root):
            raise ArtifactPathError(f"Artifact key escapes the storage root: {key!r}")
        return target.relative_to(self._root)

    @contextmanager
    def _directory(self, target: Path, *, create: bool = False) -> Iterator[int]:
        # Anchor traversal to a directory descriptor and refuse symlinks swapped in after resolve().
        fd = os.open(self._root, _DIRECTORY_FLAGS)
        try:
            for part in target.parent.parts:
                if create:
                    with suppress(FileExistsError):
                        os.mkdir(part, dir_fd=fd)
                child = os.open(part, _DIRECTORY_FLAGS, dir_fd=fd)
                os.close(fd)
                fd = child
            yield fd
        except OSError as exc:
            if exc.errno in {errno.ELOOP, errno.ENOTDIR}:
                raise ArtifactPathError(f"Unsafe artifact path: {target.as_posix()!r}") from exc
            raise
        finally:
            os.close(fd)

    @contextmanager
    def _open_read(self, key: str) -> Iterator[BinaryIO]:
        target = self._resolve_key(key)
        try:
            with self._directory(target) as fd:
                file_fd = os.open(
                    target.name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=fd
                )
                with os.fdopen(file_fd, "rb") as stream:
                    if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
                        raise ArtifactPathError(f"Artifact is not a regular file: {key!r}")
                    yield stream
        except FileNotFoundError as exc:
            raise ArtifactNotFoundError(f"Artifact not found: {key!r}") from exc
        except OSError as exc:
            raise StorageError(f"Cannot read artifact: {key!r}") from exc

    async def put_bytes(self, key: str, data: bytes) -> str:
        await asyncio.to_thread(self._put_bytes, key, data)
        return key

    def _put_bytes(self, key: str, data: bytes) -> None:
        target = self._resolve_key(key)
        try:
            with self._directory(target, create=True) as fd:
                temp_name = f".{uuid4().hex}.tmp"
                temp_fd = os.open(temp_name, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600, dir_fd=fd)
                try:
                    with os.fdopen(temp_fd, "wb") as stream:
                        stream.write(data)
                    os.replace(temp_name, target.name, src_dir_fd=fd, dst_dir_fd=fd)
                finally:
                    with suppress(FileNotFoundError):
                        os.unlink(temp_name, dir_fd=fd)
        except OSError as exc:
            raise StorageError(f"Cannot write artifact: {key!r}") from exc

    async def get_bytes(self, key: str) -> bytes:
        return await asyncio.to_thread(self._get_bytes, key)

    def _get_bytes(self, key: str) -> bytes:
        with self._open_read(key) as stream:
            return stream.read()

    async def put_json(self, key: str, obj: Any) -> str:
        return await asyncio.to_thread(self._put_json, key, obj)

    def _put_json(self, key: str, obj: Any) -> str:
        self._put_bytes(key, json.dumps(obj, ensure_ascii=False).encode("utf-8"))
        return key

    async def get_json(self, key: str) -> Any:
        return await asyncio.to_thread(self._get_json, key)

    def _get_json(self, key: str) -> Any:
        try:
            return json.loads(self._get_bytes(key))
        except ValueError as exc:
            raise StorageError(f"Invalid JSON artifact: {key!r}") from exc

    async def append_jsonl(self, key: str, record: dict[str, Any]) -> str:
        target = await asyncio.to_thread(self._resolve_key, key)
        lock = self._append_locks.setdefault(target, asyncio.Lock())
        async with lock:
            line_no = await asyncio.to_thread(self._append_jsonl, key, target, record)
        return f"{key}#L{line_no}"

    def _append_jsonl(self, key: str, target: Path, record: dict[str, Any]) -> int:
        line = (json.dumps(record, ensure_ascii=False) + "\n").encode("utf-8")
        try:
            with self._directory(target, create=True) as fd:
                file_fd = os.open(
                    target.name,
                    os.O_RDWR | os.O_CREAT | os.O_APPEND | os.O_NOFOLLOW | os.O_NONBLOCK,
                    0o600,
                    dir_fd=fd,
                )
                with os.fdopen(file_fd, "a+b") as stream:
                    if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
                        raise ArtifactPathError(f"Artifact is not a regular file: {key!r}")
                    # The OS lock also covers other store instances and cancelled async callers.
                    fcntl.flock(stream.fileno(), fcntl.LOCK_EX)
                    stream.seek(0)
                    line_no = 0
                    last_line_terminated = True
                    for previous in stream:
                        line_no += 1
                        last_line_terminated = previous.endswith(b"\n")
                    if not last_line_terminated:
                        line = b"\n" + line
                    stream.write(line)
            return line_no + 1
        except OSError as exc:
            raise StorageError(f"Cannot append to artifact: {key!r}") from exc

    async def read_jsonl(self, key: str) -> list[dict[str, Any]]:
        return await asyncio.to_thread(self._read_jsonl, key)

    def _read_jsonl(self, key: str) -> list[dict[str, Any]]:
        with self._open_read(key) as stream:
            fcntl.flock(stream.fileno(), fcntl.LOCK_SH)
            return [self._decode_record(line, key) for line in stream]

    async def read_jsonl_line(self, ref: str) -> dict[str, Any]:
        key, line_no = parse_jsonl_ref(ref)
        return await asyncio.to_thread(self._read_jsonl_line, key, line_no)

    def _read_jsonl_line(self, key: str, line_no: int) -> dict[str, Any]:
        with self._open_read(key) as stream:
            fcntl.flock(stream.fileno(), fcntl.LOCK_SH)
            for index, line in enumerate(stream, 1):
                if index == line_no:
                    return self._decode_record(line, f"{key}#L{line_no}")
        raise ArtifactNotFoundError(f"Artifact line not found: {key}#L{line_no}")

    @staticmethod
    def _decode_record(line: bytes, ref: str) -> dict[str, Any]:
        try:
            record = json.loads(line)
        except ValueError as exc:
            raise StorageError(f"Invalid JSONL record: {ref!r}") from exc
        if not isinstance(record, dict):
            raise StorageError(f"JSONL record must be an object: {ref!r}")
        return record

    async def exists(self, key: str) -> bool:
        return await asyncio.to_thread(self._exists, key)

    def _exists(self, key: str) -> bool:
        target = self._resolve_key(key)
        try:
            with self._directory(target) as fd:
                mode = os.stat(target.name, dir_fd=fd, follow_symlinks=False).st_mode
                if stat.S_ISLNK(mode):
                    raise ArtifactPathError(f"Unsafe artifact path: {key!r}")
                return stat.S_ISREG(mode)
        except FileNotFoundError:
            return False
        except OSError as exc:
            raise StorageError(f"Cannot check artifact: {key!r}") from exc

    async def delete(self, key: str) -> None:
        await asyncio.to_thread(self._delete, key)

    def _delete(self, key: str) -> None:
        target = self._resolve_key(key)
        try:
            with self._directory(target) as fd:
                os.unlink(target.name, dir_fd=fd)
        except FileNotFoundError:
            return
        except OSError as exc:
            raise StorageError(f"Cannot delete artifact: {key!r}") from exc

    async def list_keys(self, prefix: str) -> list[str]:
        return await asyncio.to_thread(self._list_keys, prefix)

    def _list_keys(self, prefix: str) -> list[str]:
        target = self._resolve_key(prefix)
        keys: list[str] = []
        try:
            with self._directory(target) as parent_fd:
                mode = os.lstat(target.name, dir_fd=parent_fd).st_mode
                if stat.S_ISLNK(mode):
                    raise ArtifactPathError(f"Unsafe artifact path: {prefix!r}")
                if stat.S_ISREG(mode):
                    return [target.as_posix()]
                if not stat.S_ISDIR(mode):
                    raise ArtifactPathError(f"Artifact path is not a directory: {prefix!r}")
                dir_fd = os.open(target.name, _DIRECTORY_FLAGS, dir_fd=parent_fd)
                try:
                    self._collect_dir_keys(dir_fd, target, keys)
                finally:
                    os.close(dir_fd)
        except FileNotFoundError:
            return []
        except ArtifactPathError:
            raise
        except OSError as exc:
            if exc.errno in {errno.ELOOP, errno.ENOTDIR}:
                raise ArtifactPathError(f"Unsafe artifact path: {prefix!r}") from exc
            raise StorageError(f"Cannot list artifacts under: {prefix!r}") from exc
        keys.sort()
        return keys

    def _collect_dir_keys(self, dir_fd: int, relative: Path, keys: list[str]) -> None:
        for name in os.listdir(dir_fd):
            child_rel = relative / name
            mode = os.lstat(name, dir_fd=dir_fd).st_mode
            if stat.S_ISLNK(mode):
                raise ArtifactPathError(f"Unsafe artifact path: {child_rel.as_posix()!r}")
            if stat.S_ISDIR(mode):
                child_fd = os.open(name, _DIRECTORY_FLAGS, dir_fd=dir_fd)
                try:
                    self._collect_dir_keys(child_fd, child_rel, keys)
                finally:
                    os.close(child_fd)
            elif stat.S_ISREG(mode):
                keys.append(child_rel.as_posix())
            else:
                raise ArtifactPathError(f"Unsupported artifact entry: {child_rel.as_posix()!r}")

    async def delete_prefix(self, prefix: str) -> int:
        return await asyncio.to_thread(self._delete_prefix, prefix)

    def _delete_prefix(self, prefix: str) -> int:
        target = self._resolve_key(prefix)
        try:
            with self._directory(target) as parent_fd:
                mode = os.lstat(target.name, dir_fd=parent_fd).st_mode
                if stat.S_ISLNK(mode):
                    raise ArtifactPathError(f"Unsafe artifact path: {prefix!r}")
                if stat.S_ISREG(mode):
                    os.unlink(target.name, dir_fd=parent_fd)
                    return 1
                if not stat.S_ISDIR(mode):
                    raise ArtifactPathError(f"Artifact path is not a directory: {prefix!r}")
                dir_fd = os.open(target.name, _DIRECTORY_FLAGS, dir_fd=parent_fd)
                try:
                    deleted = self._delete_dir_contents(dir_fd, target)
                finally:
                    os.close(dir_fd)
                os.rmdir(target.name, dir_fd=parent_fd)
                return deleted
        except FileNotFoundError:
            return 0
        except ArtifactPathError:
            raise
        except OSError as exc:
            if exc.errno in {errno.ELOOP, errno.ENOTDIR}:
                raise ArtifactPathError(f"Unsafe artifact path: {prefix!r}") from exc
            raise StorageError(f"Cannot delete artifact prefix: {prefix!r}") from exc

    def _delete_dir_contents(self, dir_fd: int, relative: Path) -> int:
        deleted = 0
        for name in os.listdir(dir_fd):
            child_rel = relative / name
            mode = os.lstat(name, dir_fd=dir_fd).st_mode
            if stat.S_ISLNK(mode):
                raise ArtifactPathError(f"Unsafe artifact path: {child_rel.as_posix()!r}")
            if stat.S_ISDIR(mode):
                child_fd = os.open(name, _DIRECTORY_FLAGS, dir_fd=dir_fd)
                try:
                    deleted += self._delete_dir_contents(child_fd, child_rel)
                finally:
                    os.close(child_fd)
                os.rmdir(name, dir_fd=dir_fd)
            elif stat.S_ISREG(mode):
                os.unlink(name, dir_fd=dir_fd)
                deleted += 1
            else:
                raise ArtifactPathError(f"Unsupported artifact entry: {child_rel.as_posix()!r}")
        return deleted
