"""Private staged and committed image assets for the template library."""

from __future__ import annotations

import hashlib
import json
import os
import re
import secrets
import stat
import time
import uuid
from pathlib import Path

from zebra_print.i18n import LocalizedValueError
from zebra_print.image_assets import MAX_IMAGE_BYTES, validate_image

MAX_ASSET_FILES = 200
MAX_ASSET_STORAGE_BYTES = 20 * 1024 * 1024
STAGED_ASSET_TTL_SECONDS = 24 * 60 * 60
_ASSET_ID_PATTERN = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[1-8][0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}")
_OWNER_PATTERN = re.compile(r"[0-9a-f]{64}")
_ASSET_NAME_PATTERN = re.compile(r"([0-9a-f-]{36})\.(png|svg)")


def _check_private_directory(descriptor: int) -> None:
    info = os.fstat(descriptor)
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.geteuid():
        raise OSError("Image asset directory ownership is invalid")
    os.fchmod(descriptor, 0o700)


def _open_directory(parent_fd: int, name: str, *, create: bool = False) -> int:
    if create:
        try:
            os.mkdir(name, mode=0o700, dir_fd=parent_fd)
        except FileExistsError:
            pass
    descriptor = os.open(name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=parent_fd)
    try:
        _check_private_directory(descriptor)
    except BaseException:
        os.close(descriptor)
        raise
    return descriptor


def initialize_asset_store(root: Path) -> None:
    assets = Path(root) / "assets"
    assets.mkdir(mode=0o700, exist_ok=True)
    root_fd = os.open(Path(root), os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        _check_private_directory(root_fd)
        assets_fd = _open_directory(root_fd, "assets")
        try:
            staging_fd = _open_directory(assets_fd, "staged", create=True)
            os.close(staging_fd)
        finally:
            os.close(assets_fd)
    finally:
        os.close(root_fd)


def _owner_name(owner: str) -> str:
    if not isinstance(owner, str) or not owner or len(owner) > 256:
        raise LocalizedValueError("error.template_invalid")
    return hashlib.sha256(owner.encode("utf-8")).hexdigest()


def _atomic_write(directory_fd: int, filename: str, contents: bytes) -> None:
    temporary = f".{secrets.token_hex(16)}.tmp"
    descriptor = os.open(
        temporary,
        os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
        0o600,
        dir_fd=directory_fd,
    )
    try:
        os.fchmod(descriptor, 0o600)
        with os.fdopen(descriptor, "wb", closefd=False) as output:
            output.write(contents)
            output.flush()
            os.fsync(descriptor)
        os.replace(temporary, filename, src_dir_fd=directory_fd, dst_dir_fd=directory_fd)
        os.fsync(directory_fd)
    except BaseException:
        try:
            os.unlink(temporary, dir_fd=directory_fd)
        except FileNotFoundError:
            pass
        raise
    finally:
        os.close(descriptor)


def _safe_file_bytes(directory_fd: int, filename: str) -> bytes:
    descriptor = os.open(filename, os.O_RDONLY | os.O_NOFOLLOW, dir_fd=directory_fd)
    try:
        info = os.fstat(descriptor)
        if (
            not stat.S_ISREG(info.st_mode)
            or info.st_uid != os.geteuid()
            or info.st_size > MAX_IMAGE_BYTES
        ):
            raise OSError("Image asset file is invalid")
        chunks = bytearray()
        while len(chunks) <= MAX_IMAGE_BYTES:
            block = os.read(descriptor, min(8192, MAX_IMAGE_BYTES + 1 - len(chunks)))
            if not block:
                break
            chunks.extend(block)
        if not chunks or len(chunks) > MAX_IMAGE_BYTES:
            raise OSError("Image asset file size is invalid")
        return bytes(chunks)
    finally:
        os.close(descriptor)


def _validated_asset(directory_fd: int, filename: str, element: dict[str, object], missing_key: str) -> bytes:
    try:
        contents = _safe_file_bytes(directory_fd, filename)
        image_format, safe_contents, _, _ = validate_image(contents)
    except FileNotFoundError:
        raise
    except (OSError, LocalizedValueError) as exc:
        raise LocalizedValueError(missing_key) from exc
    if (
        image_format != element.get("asset_format")
        or safe_contents != contents
        or hashlib.sha256(contents).hexdigest() != element.get("asset_sha256")
    ):
        raise LocalizedValueError(missing_key)
    return contents


def _asset_filename(element: dict[str, object]) -> str:
    identifier = element.get("asset_id")
    image_format = element.get("asset_format")
    if (
        not isinstance(identifier, str)
        or not _ASSET_ID_PATTERN.fullmatch(identifier)
        or image_format not in {"png", "svg"}
    ):
        raise LocalizedValueError("error.template_invalid")
    return f"{identifier}.{image_format}"


def _read_staged_or_committed(
    root_fd: int, element: dict[str, object], owner: str | None, missing_key: str,
) -> tuple[bytes, bool]:
    filename = _asset_filename(element)
    assets_fd = _open_directory(root_fd, "assets")
    try:
        try:
            contents = _validated_asset(assets_fd, filename, element, missing_key)
            return contents, False
        except FileNotFoundError:
            pass
        except LocalizedValueError as exc:
            if exc.key != missing_key:
                raise
            try:
                os.stat(filename, dir_fd=assets_fd, follow_symlinks=False)
            except FileNotFoundError:
                pass
            else:
                raise
        if owner is None:
            raise LocalizedValueError(missing_key)
        staged_fd = _open_directory(assets_fd, "staged")
        try:
            owner_fd = _open_directory(staged_fd, _owner_name(owner))
            try:
                return _validated_asset(owner_fd, filename, element, missing_key), True
            finally:
                os.close(owner_fd)
        finally:
            os.close(staged_fd)
    except LocalizedValueError:
        raise
    except (FileNotFoundError, OSError) as exc:
        raise LocalizedValueError(missing_key) from exc
    finally:
        os.close(assets_fd)


def read_asset(root_fd: int, element: dict[str, object], owner: str | None = None) -> bytes:
    contents, _ = _read_staged_or_committed(root_fd, element, owner, "error.template_corrupt")
    return contents


def verify_asset_reference(root_fd: int, element: dict[str, object]) -> None:
    filename = _asset_filename(element)
    try:
        assets_fd = _open_directory(root_fd, "assets")
    except OSError as exc:
        raise LocalizedValueError("error.template_corrupt") from exc
    try:
        try:
            contents = _safe_file_bytes(assets_fd, filename)
        except OSError as exc:
            raise LocalizedValueError("error.template_corrupt") from exc
        image_format = element.get("asset_format")
        has_expected_header = (
            contents.startswith(b"\x89PNG\r\n\x1a\n") if image_format == "png"
            else contents.lstrip().startswith(b"<")
        )
        if not has_expected_header or hashlib.sha256(contents).hexdigest() != element.get("asset_sha256"):
            raise LocalizedValueError("error.template_corrupt")
    finally:
        os.close(assets_fd)


def _prune_stale_staging(staging_fd: int) -> None:
    cutoff = time.time() - STAGED_ASSET_TTL_SECONDS
    for owner_name in os.listdir(staging_fd):
        if not _OWNER_PATTERN.fullmatch(owner_name):
            continue
        try:
            info = os.stat(owner_name, dir_fd=staging_fd, follow_symlinks=False)
            if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.geteuid() or info.st_mtime >= cutoff:
                continue
            owner_fd = _open_directory(staging_fd, owner_name)
        except (FileNotFoundError, OSError):
            continue
        try:
            for filename in os.listdir(owner_fd):
                if not _ASSET_NAME_PATTERN.fullmatch(filename):
                    continue
                try:
                    file_info = os.stat(filename, dir_fd=owner_fd, follow_symlinks=False)
                    if stat.S_ISREG(file_info.st_mode) and file_info.st_uid == os.geteuid():
                        os.unlink(filename, dir_fd=owner_fd)
                except FileNotFoundError:
                    pass
        finally:
            os.close(owner_fd)
        try:
            os.rmdir(owner_name, dir_fd=staging_fd)
        except OSError:
            pass


def _asset_usage(assets_fd: int, staging_fd: int) -> tuple[int, int]:
    count = 0
    size = 0
    directories = [(assets_fd, None)]
    for owner_name in os.listdir(staging_fd):
        if not _OWNER_PATTERN.fullmatch(owner_name):
            continue
        try:
            directories.append((_open_directory(staging_fd, owner_name), owner_name))
        except OSError:
            continue
    try:
        for directory_fd, owner_name in directories:
            for filename in os.listdir(directory_fd):
                if owner_name is None and filename == "staged":
                    continue
                if not _ASSET_NAME_PATTERN.fullmatch(filename):
                    continue
                try:
                    info = os.stat(filename, dir_fd=directory_fd, follow_symlinks=False)
                except FileNotFoundError:
                    continue
                if stat.S_ISREG(info.st_mode) and info.st_uid == os.geteuid():
                    count += 1
                    size += info.st_size
    finally:
        for directory_fd, owner_name in directories:
            if owner_name is not None:
                os.close(directory_fd)
    return count, size


def upload_asset(root_fd: int, owner: str, contents: bytes) -> dict[str, object]:
    image_format, safe_contents, width, height = validate_image(contents)
    owner_name = _owner_name(owner)
    cleanup_unreferenced_assets(root_fd)
    assets_fd = _open_directory(root_fd, "assets")
    try:
        staging_fd = _open_directory(assets_fd, "staged")
        try:
            _prune_stale_staging(staging_fd)
            count, size = _asset_usage(assets_fd, staging_fd)
            if count >= MAX_ASSET_FILES or size + len(safe_contents) > MAX_ASSET_STORAGE_BYTES:
                raise LocalizedValueError("error.image_library_full", {"max": MAX_ASSET_FILES})
            owner_fd = _open_directory(staging_fd, owner_name, create=True)
            try:
                identifier = str(uuid.uuid4())
                filename = f"{identifier}.{image_format}"
                _atomic_write(owner_fd, filename, safe_contents)
            finally:
                os.close(owner_fd)
        finally:
            os.close(staging_fd)
    finally:
        os.close(assets_fd)
    return {
        "asset_id": identifier,
        "asset_sha256": hashlib.sha256(safe_contents).hexdigest(),
        "asset_format": image_format,
        "width": width,
        "height": height,
    }


def _asset_references(elements: list[dict[str, object]]) -> list[dict[str, object]]:
    unique: dict[str, dict[str, object]] = {}
    for element in elements:
        if element.get("type") == "image":
            filename = _asset_filename(element)
            existing = unique.get(filename)
            if existing is not None and existing != element:
                raise LocalizedValueError("error.template_invalid")
            unique[filename] = element
    return list(unique.values())


def promote_assets(root_fd: int, elements: list[dict[str, object]], owner: str | None) -> list[str]:
    references = _asset_references(elements)
    if not references:
        return []
    if owner is None:
        for element in references:
            _read_staged_or_committed(root_fd, element, None, "error.template_invalid")
        return []
    assets_fd = _open_directory(root_fd, "assets")
    staged_fd = _open_directory(assets_fd, "staged")
    owner_fd = _open_directory(staged_fd, _owner_name(owner), create=True)
    moved: list[str] = []
    try:
        for element in references:
            filename = _asset_filename(element)
            try:
                _validated_asset(assets_fd, filename, element, "error.template_invalid")
                continue
            except FileNotFoundError:
                pass
            except LocalizedValueError as exc:
                try:
                    os.stat(filename, dir_fd=assets_fd, follow_symlinks=False)
                except FileNotFoundError:
                    pass
                else:
                    raise exc
            try:
                _validated_asset(owner_fd, filename, element, "error.template_invalid")
            except FileNotFoundError as exc:
                raise LocalizedValueError("error.template_invalid") from exc
            os.rename(filename, filename, src_dir_fd=owner_fd, dst_dir_fd=assets_fd)
            os.fsync(assets_fd)
            os.fsync(owner_fd)
            moved.append(filename)
    except BaseException:
        for filename in reversed(moved):
            try:
                os.rename(filename, filename, src_dir_fd=assets_fd, dst_dir_fd=owner_fd)
            except OSError:
                pass
        raise
    finally:
        os.close(owner_fd)
        os.close(staged_fd)
        os.close(assets_fd)
    return moved


def rollback_promoted_assets(root_fd: int, owner: str | None, filenames: list[str]) -> None:
    if not filenames or owner is None:
        return
    assets_fd = _open_directory(root_fd, "assets")
    try:
        staged_fd = _open_directory(assets_fd, "staged")
        try:
            owner_fd = _open_directory(staged_fd, _owner_name(owner), create=True)
            try:
                for filename in reversed(filenames):
                    os.rename(filename, filename, src_dir_fd=assets_fd, dst_dir_fd=owner_fd)
                os.fsync(owner_fd)
                os.fsync(assets_fd)
            finally:
                os.close(owner_fd)
        finally:
            os.close(staged_fd)
    finally:
        os.close(assets_fd)


def _collect_references(root_fd: int) -> set[str] | None:
    referenced: set[str] = set()
    for filename in os.listdir(root_fd):
        if not filename.endswith(".json") or not _ASSET_ID_PATTERN.fullmatch(filename[:-5]):
            continue
        try:
            descriptor = os.open(filename, os.O_RDONLY | os.O_NOFOLLOW, dir_fd=root_fd)
            try:
                info = os.fstat(descriptor)
                if not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid() or info.st_size > 64 * 1024:
                    return None
                contents = bytearray()
                while len(contents) <= 64 * 1024:
                    block = os.read(descriptor, min(8192, 64 * 1024 + 1 - len(contents)))
                    if not block:
                        break
                    contents.extend(block)
                if len(contents) > 64 * 1024:
                    return None
            finally:
                os.close(descriptor)
            record = json.loads(contents)
        except (OSError, ValueError, TypeError, json.JSONDecodeError):
            return None
        elements = record.get("elements") if isinstance(record, dict) else None
        if not isinstance(elements, list):
            continue
        for element in elements:
            identifier = element.get("asset_id") if isinstance(element, dict) else None
            if isinstance(identifier, str) and _ASSET_ID_PATTERN.fullmatch(identifier):
                referenced.add(identifier)
    return referenced


def cleanup_unreferenced_assets(root_fd: int) -> None:
    referenced = _collect_references(root_fd)
    if referenced is None:
        return
    cutoff = time.time() - STAGED_ASSET_TTL_SECONDS
    assets_fd = _open_directory(root_fd, "assets")
    try:
        for filename in os.listdir(assets_fd):
            match = _ASSET_NAME_PATTERN.fullmatch(filename)
            if not match or match.group(1) in referenced:
                continue
            try:
                info = os.stat(filename, dir_fd=assets_fd, follow_symlinks=False)
                if (
                    stat.S_ISREG(info.st_mode)
                    and info.st_uid == os.geteuid()
                    and info.st_mtime < cutoff
                ):
                    os.unlink(filename, dir_fd=assets_fd)
            except FileNotFoundError:
                pass
        os.fsync(assets_fd)
    finally:
        os.close(assets_fd)


def remove_staged_assets(root_fd: int, elements: list[dict[str, object]], owner: str | None) -> None:
    if owner is None:
        return
    references = _asset_references(elements)
    if not references:
        return
    assets_fd = _open_directory(root_fd, "assets")
    try:
        staged_fd = _open_directory(assets_fd, "staged")
        try:
            owner_name = _owner_name(owner)
            try:
                owner_fd = _open_directory(staged_fd, owner_name)
            except FileNotFoundError:
                return
            try:
                for element in references:
                    try:
                        os.unlink(_asset_filename(element), dir_fd=owner_fd)
                    except FileNotFoundError:
                        pass
                os.fsync(owner_fd)
            finally:
                os.close(owner_fd)
            try:
                os.rmdir(owner_name, dir_fd=staged_fd)
            except OSError:
                pass
        finally:
            os.close(staged_fd)
    finally:
        os.close(assets_fd)