"""Portable, validated location policy for BotPyton's persistent data.

BOTPYTON_DATA_DIR points to the .cerebro data root (not the parent Data folder).
Without an override, source runs preserve their existing project-relative layout.
Frozen onedir builds use a sibling Data/.cerebro directory next to App/.
"""
from __future__ import annotations

import os
import stat
import sys
from pathlib import Path
from typing import Mapping

from .application_cache import _is_link_or_reparse

DATA_DIR_ENV = "BOTPYTON_DATA_DIR"
PORTABLE_DATA_REFERENCE_PREFIX = "@botpyton-data/"


class DataPathError(ValueError):
    """Raised when persistent-data location cannot be validated safely."""


def _safe_absolute_directory(path: str | Path, *, label: str) -> Path:
    """Normalize an absolute directory path and reject existing links/reparse points."""
    requested = Path(path).expanduser()
    if not requested.is_absolute():
        raise DataPathError(f"{label} must be an absolute path")
    absolute = Path(os.path.abspath(str(requested)))
    current = Path(absolute.anchor)
    for component in absolute.parts[1:]:
        current = current / component
        try:
            info = current.lstat()
        except FileNotFoundError:
            continue
        except OSError as exc:
            raise DataPathError(f"{label} path component could not be inspected: {current}") from exc
        if _is_link_or_reparse(current):
            raise DataPathError(f"{label} cannot contain a symbolic link or Windows reparse point: {current}")
        if not stat.S_ISDIR(info.st_mode):
            raise DataPathError(f"{label} path component is not a directory: {current}")
    return absolute


def is_portable_data_mode(*, environ: Mapping[str, str] | None = None, frozen: bool | None = None) -> bool:
    """Return whether data should live independently from the source/application folder."""
    env = os.environ if environ is None else environ
    frozen_runtime = bool(getattr(sys, "frozen", False)) if frozen is None else bool(frozen)
    return DATA_DIR_ENV in env or frozen_runtime


def get_app_data_root(
    project_root: str | Path | None = None,
    *,
    environ: Mapping[str, str] | None = None,
    frozen: bool | None = None,
    executable: str | Path | None = None,
) -> Path:
    """Return the validated .cerebro root, honoring an explicit portable data path."""
    env = os.environ if environ is None else environ
    override = env.get(DATA_DIR_ENV)
    if override is not None:
        if not isinstance(override, str) or not override.strip():
            raise DataPathError(f"{DATA_DIR_ENV} cannot be empty when configured")
        return _safe_absolute_directory(override, label=DATA_DIR_ENV)

    frozen_runtime = bool(getattr(sys, "frozen", False)) if frozen is None else bool(frozen)
    if frozen_runtime:
        executable_path = Path(executable or sys.executable).expanduser()
        if not executable_path.is_absolute():
            raise DataPathError("Frozen BotPyton executable path must be absolute")
        if _is_link_or_reparse(executable_path) or not executable_path.is_file():
            raise DataPathError("Frozen BotPyton executable must be a regular file, not a link/reparse point")
        application_dir = executable_path.parent
        portable_root = application_dir.parent if application_dir.name.casefold() == "app" else application_dir
        return _safe_absolute_directory(
            portable_root / "Data" / ".cerebro",
            label="Portable BotPyton data directory",
        )

    root = Path(project_root if project_root is not None else Path.cwd()).expanduser()
    try:
        root = root.resolve(strict=True)
    except (OSError, RuntimeError, ValueError) as exc:
        raise DataPathError("Project data root could not be resolved safely") from exc
    if not root.is_dir():
        raise DataPathError("Project data root must be an existing directory")
    return _safe_absolute_directory(root / ".cerebro", label="Project .cerebro directory")


def ensure_data_directory(
    *parts: str,
    project_root: str | Path | None = None,
    data_root: str | Path | None = None,
) -> Path:
    """Create one controlled data subdirectory and revalidate its path afterwards."""
    if data_root is not None and project_root is not None:
        raise DataPathError("Specify either project_root or data_root, not both")
    root = (
        _safe_absolute_directory(data_root, label="BotPyton data directory")
        if data_root is not None else get_app_data_root(project_root)
    )
    target = root
    for part in parts:
        if (
            not isinstance(part, str) or not part or part in {".", ".."}
            or Path(part).is_absolute() or len(Path(part).parts) != 1
            or "/" in part or "\\" in part or ":" in part
        ):
            raise DataPathError("Data directory components must be simple relative names")
        target = target / part
    _safe_absolute_directory(target, label="BotPyton data subdirectory")
    try:
        target.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise DataPathError(f"BotPyton data directory could not be created: {target}") from exc
    return _safe_absolute_directory(target, label="BotPyton data subdirectory")


def default_memory_path() -> Path:
    """Preserve source-mode default; portable mode stores queue/memory beside the application."""
    if is_portable_data_mode():
        return get_app_data_root() / "memory" / "state.json"
    return Path(".cerebro") / "memory" / "state.json"


def default_workspace_parent() -> Path:
    """Use the portable data volume for isolated worktrees only in portable mode."""
    if is_portable_data_mode():
        return get_app_data_root() / "workspaces"
    return Path.home() / ".botpyton" / "workspaces"


def data_path_reference(
    path: str | Path,
    *,
    project_root: str | Path,
    data_root: str | Path,
) -> str:
    """Return a legacy project-relative path or a validated portable-data reference."""
    target = Path(path).expanduser().resolve(strict=False)
    project = Path(project_root).expanduser().resolve(strict=True)
    data = Path(data_root).expanduser().resolve(strict=False)
    try:
        return target.relative_to(project).as_posix()
    except ValueError:
        try:
            relative = target.relative_to(data)
        except ValueError as exc:
            raise DataPathError("Persisted data path is outside both the project and BotPyton data roots") from exc
        if not relative.parts or any(part in {".", ".."} for part in relative.parts):
            raise DataPathError("Portable data reference contains an unsafe path")
        return PORTABLE_DATA_REFERENCE_PREFIX + relative.as_posix()
