#!/usr/bin/env python3
"""Sync/Drift Contract v1 engine for dotfiles (`dots`, stdlib-only).

Evaluates and controls drift on the `configs` layer scoped strictly to the
active profile defined by `configs/profiles.tsv` and `configs/manifest.tsv`.
"""

from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path, PurePosixPath
from typing import Any, Mapping, Sequence

SCHEMA_VERSION = 1
CONTRACT_ID = "sync-drift/v1"
TOOL_NAME = "dots"

VALID_POLICIES = ("auto", "warn", "block", "off")
VALID_STATUSES = ("ok", "drift", "legacy", "error")
STATUS_PRECEDENCE = {"ok": 0, "legacy": 1, "drift": 2, "error": 3}

DEFAULT_POLICY = "warn"
DEFAULT_COOLDOWN_SECONDS = 3600

IGNORED_DIR_NAMES = frozenset({"__pycache__", ".git", ".pytest_cache", ".mypy_cache", ".ruff_cache"})
IGNORED_FILE_NAMES = frozenset({".DS_Store"})
IGNORED_SUFFIXES = (".pyc", ".pyo", ".tmp", ".bak", ".swp")

_PROFILE_ALIASES = {"ssh": "server", "headless": "server", "remote": "server"}
_SENSITIVE_BASENAMES = frozenset({".env", "credentials.json", "service-account.json", "mcp_config.json"})
_SENSITIVE_SUFFIXES = (".pem", ".key", ".p12", ".pfx", ".sqlite", ".sqlite3", ".sqlite-wal", ".sqlite-shm")
_SENSITIVE_SEGMENT_RE = re.compile(r"(secret|token)", re.IGNORECASE)
_TRUTHY_VALUES = frozenset({"1", "true", "yes", "on"})
_FALSY_VALUES = frozenset({"0", "false", "no", "off"})


class DriftSafetyError(RuntimeError):
    """Raised when a symlink escape, forbidden target, or sensitive path is detected."""


def _utc_now_iso() -> str:
    return dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _parse_bool(value: Any) -> bool | None:
    if isinstance(value, bool):
        return value
    if value is None:
        return None
    text = str(value).strip().lower()
    if text in _TRUTHY_VALUES:
        return True
    if text in _FALSY_VALUES:
        return False
    return None


def _norm_path(raw: str | Path, *, home_dir: Path, base_dir: Path | None = None) -> Path:
    text = str(raw).strip()
    if text == "~":
        expanded = str(home_dir)
    elif text.startswith("~/"):
        expanded = str(home_dir / text[2:])
    else:
        expanded = os.path.expanduser(text)
    path = Path(expanded)
    if not path.is_absolute() and base_dir is not None:
        path = base_dir / path
    return Path(os.path.abspath(str(path)))


def _display_repo_path(repo_root: Path, home_dir: Path) -> str:
    try:
        rel = repo_root.resolve().relative_to(home_dir.resolve()).as_posix()
        return "~" if rel == "." else f"~/{rel}"
    except ValueError:
        return shlex.quote(str(repo_root))


def _is_ignored_rel(rel_posix: str) -> bool:
    parts = PurePosixPath(rel_posix).parts
    if not parts:
        return True
    if any(part in IGNORED_DIR_NAMES for part in parts[:-1]):
        return True
    name = parts[-1]
    if name in IGNORED_DIR_NAMES or name in IGNORED_FILE_NAMES:
        return True
    return name.endswith(IGNORED_SUFFIXES)


def is_sensitive_path(rel_path: str) -> bool:
    """Return True if rel_path matches secret/credential/database filenames."""
    clean = rel_path.replace("\\", "/").strip("/")
    if not clean:
        return False
    parts = PurePosixPath(clean).parts
    name_lower = parts[-1].lower()
    if name_lower in _SENSITIVE_BASENAMES or name_lower.startswith(".env."):
        return True
    if name_lower.endswith(_SENSITIVE_SUFFIXES):
        return True
    return any(_SENSITIVE_SEGMENT_RE.search(part) for part in parts)


def _read_json_dict(path: Path) -> dict[str, Any]:
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _atomic_write_json(path: Path, payload: Mapping[str, Any], *, mode: int = 0o600) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.parent.name == "dots":
        try:
            os.chmod(path.parent, 0o700)
        except OSError:
            pass
    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=str(path.parent))
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(payload, fh, ensure_ascii=False, indent=2)
            fh.write("\n")
        os.chmod(tmp_path, mode)
        os.replace(tmp_path, path)
    finally:
        if tmp_path.exists():
            tmp_path.unlink(missing_ok=True)


def _read_kv_key(path: Path, key: str, default: str = "") -> str:
    if not path.is_file():
        return default
    val = ""
    try:
        for raw_line in path.read_text(encoding="utf-8", errors="replace").splitlines():
            line = raw_line.strip()
            if not line or line.startswith("#"):
                continue
            if line.startswith(f"{key}="):
                val = line.split("=", 1)[1].strip()
    except OSError:
        return default
    return val or default


def normalize_profile_name(name: str) -> str:
    clean = str(name or "").strip()
    return _PROFILE_ALIASES.get(clean, clean)


def load_profiles(profiles_path: Path) -> dict[str, dict[str, Any]]:
    if not profiles_path.is_file():
        raise FileNotFoundError(f"Missing profiles file: {profiles_path}")
    profiles: dict[str, dict[str, Any]] = {}
    for raw_line in profiles_path.read_text(encoding="utf-8").splitlines():
        if not raw_line.strip() or raw_line.lstrip().startswith("#"):
            continue
        cols = raw_line.split("\t")
        if len(cols) < 4:
            continue
        pname = cols[0].strip()
        comps = tuple(c.strip() for c in cols[1].split(",") if c.strip())
        profiles[pname] = {
            "name": pname,
            "components": comps,
            "bootstrap_flags": tuple(f.strip() for f in cols[2].split(",") if f.strip()),
            "check_fonts": cols[3].strip() == "1",
            "description": cols[4].strip() if len(cols) > 4 else "",
        }
    return profiles


def load_manifest_rows(manifest_path: Path) -> list[dict[str, str]]:
    if not manifest_path.is_file():
        raise FileNotFoundError(f"Missing manifest file: {manifest_path}")
    rows: list[dict[str, str]] = []
    for raw_line in manifest_path.read_text(encoding="utf-8").splitlines():
        if not raw_line.strip() or raw_line.lstrip().startswith("#"):
            continue
        cols = raw_line.split("\t")
        if len(cols) < 3:
            continue
        rows.append(
            {
                "component": cols[0].strip(),
                "repo_rel": cols[1].strip(),
                "target_rel": cols[2].strip(),
                "description": cols[3].strip() if len(cols) > 3 else "",
            }
        )
    return rows


def detect_suggested_profile(env: Mapping[str, str]) -> str:
    if env.get("WSL_DISTRO_NAME") or Path("/proc/sys/fs/binfmt_misc/WSLInterop").exists():
        return "wsl"
    try:
        if "microsoft" in Path("/proc/version").read_text(encoding="utf-8", errors="ignore").lower():
            return "wsl"
    except OSError:
        pass
    if env.get("SSH_CONNECTION") or env.get("SSH_CLIENT") or env.get("SSH_TTY"):
        return "server"
    if not env.get("DISPLAY") and not env.get("WAYLAND_DISPLAY"):
        return "server"
    return "desktop"


def resolve_active_profile(
    profiles: Mapping[str, dict[str, Any]],
    *,
    cli_profile: str | None,
    dots_config_file: Path,
    env: Mapping[str, str],
) -> tuple[str, str]:
    override = cli_profile or env.get("DOTS_PROFILE") or ""
    if override.strip():
        norm = normalize_profile_name(override)
        if norm not in profiles:
            raise ValueError(f"Unknown profile {override!r}; expected one of {', '.join(sorted(profiles))}")
        return norm, "override"

    saved = _read_kv_key(dots_config_file, "PROFILE", "")
    if saved:
        norm = normalize_profile_name(saved)
        if norm in profiles:
            return norm, "saved"

    suggested = detect_suggested_profile(env)
    if suggested in profiles:
        return suggested, "auto-detected"
    if profiles:
        return next(iter(profiles)), "fallback"
    raise ValueError("No profiles defined in profiles.tsv")


def validate_safe_home_target(home_dir: Path, rel_path: str) -> Path:
    if not rel_path or rel_path.startswith("/") or rel_path.startswith("\\"):
        raise DriftSafetyError(f"Refusing unsafe target relative path: {rel_path!r}")
    parts = PurePosixPath(rel_path).parts
    if any(part in ("", ".", "..") for part in parts):
        raise DriftSafetyError(f"Refusing path traversal target: {rel_path!r}")
    if is_sensitive_path(rel_path):
        raise DriftSafetyError(f"Refusing sensitive target path: {rel_path!r}")
    if home_dir.is_symlink():
        raise DriftSafetyError(f"Refusing symlink home directory: {home_dir}")

    home_resolved = home_dir.resolve()
    cur = home_dir
    for part in parts:
        cur = cur / part
        if cur.is_symlink():
            raise DriftSafetyError(f"Refusing symlink inside target path: {cur}")

    resolved = cur.resolve()
    if not resolved.is_relative_to(home_resolved):
        raise DriftSafetyError(f"Refusing target escaping home root: {cur}")

    for forbidden_name in ("antigravity", "antigravity-cli"):
        forbidden_dir = (home_dir / ".gemini" / forbidden_name).resolve()
        if resolved == forbidden_dir or resolved.is_relative_to(forbidden_dir):
            raise DriftSafetyError(f"Refusing forbidden Antigravity directory target: {cur}")
    return cur


def validate_safe_repo_source(repo_root: Path, rel_path: str) -> Path:
    if not rel_path or rel_path.startswith("/") or rel_path.startswith("\\"):
        raise DriftSafetyError(f"Refusing unsafe source relative path: {rel_path!r}")
    parts = PurePosixPath(rel_path).parts
    if any(part in ("", ".", "..") for part in parts):
        raise DriftSafetyError(f"Refusing source path traversal: {rel_path!r}")
    if is_sensitive_path(rel_path):
        raise DriftSafetyError(f"Refusing sensitive source path: {rel_path!r}")
    if repo_root.is_symlink():
        raise DriftSafetyError(f"Refusing symlink repo root: {repo_root}")

    repo_resolved = repo_root.resolve()
    cur = repo_root
    for part in parts:
        cur = cur / part
        if cur.is_symlink():
            resolved_link = cur.resolve()
            if not resolved_link.is_relative_to(repo_resolved):
                raise DriftSafetyError(f"Refusing symlink escaping repo root: {cur}")
    if not cur.resolve().is_relative_to(repo_resolved):
        raise DriftSafetyError(f"Refusing source path escaping repo root: {cur}")
    return cur


def load_effective_config(
    *,
    repo_root: Path | None = None,
    home_dir: Path | None = None,
    state_dir: Path | None = None,
    cache_dir: Path | None = None,
    config_path: Path | None = None,
    dots_config_file: Path | None = None,
    env: Mapping[str, str] | None = None,
    profile: str | None = None,
    policy: str | None = None,
    no_sync: bool = False,
    dry_run: bool = False,
    allow_dirty: bool = False,
    quiet: bool = False,
    cooldown_seconds: int | None = None,
) -> dict[str, Any]:
    eff_env = env if env is not None else os.environ
    eff_home = (
        Path(os.path.abspath(os.path.expanduser(str(home_dir))))
        if home_dir is not None
        else Path(os.path.abspath(os.path.expanduser(eff_env.get("DOTS_HOME") or eff_env.get("HOME") or str(Path.home()))))
    )

    if repo_root is not None:
        eff_repo = _norm_path(repo_root, home_dir=eff_home)
    elif eff_env.get("DOTS_REPO_ROOT"):
        eff_repo = _norm_path(eff_env["DOTS_REPO_ROOT"], home_dir=eff_home)
    else:
        eff_repo = Path(__file__).resolve().parents[1]

    if state_dir is not None:
        eff_state = _norm_path(state_dir, home_dir=eff_home)
    elif eff_env.get("DOTS_STATE_DIR"):
        eff_state = _norm_path(eff_env["DOTS_STATE_DIR"], home_dir=eff_home)
    elif eff_env.get("XDG_STATE_HOME"):
        eff_state = _norm_path(eff_env["XDG_STATE_HOME"], home_dir=eff_home) / "dots"
    else:
        eff_state = eff_home / ".local" / "state" / "dots"

    if cache_dir is not None:
        eff_cache = _norm_path(cache_dir, home_dir=eff_home)
    elif eff_env.get("DOTS_CACHE_DIR"):
        eff_cache = _norm_path(eff_env["DOTS_CACHE_DIR"], home_dir=eff_home)
    elif eff_env.get("XDG_CACHE_HOME"):
        eff_cache = _norm_path(eff_env["XDG_CACHE_HOME"], home_dir=eff_home) / "dots"
    else:
        eff_cache = eff_home / ".cache" / "dots"

    if dots_config_file is not None:
        eff_dots_cfg = _norm_path(dots_config_file, home_dir=eff_home)
    elif eff_env.get("DOTS_CONFIG_FILE"):
        eff_dots_cfg = _norm_path(eff_env["DOTS_CONFIG_FILE"], home_dir=eff_home)
    elif eff_env.get("XDG_CONFIG_HOME"):
        eff_dots_cfg = _norm_path(eff_env["XDG_CONFIG_HOME"], home_dir=eff_home) / "dots" / "config"
    else:
        eff_dots_cfg = eff_home / ".config" / "dots" / "config"

    if config_path is not None:
        eff_user_cfg_path = _norm_path(config_path, home_dir=eff_home)
    elif eff_env.get("DOTS_DRIFT_CONFIG"):
        eff_user_cfg_path = _norm_path(eff_env["DOTS_DRIFT_CONFIG"], home_dir=eff_home)
    elif eff_env.get("XDG_CONFIG_HOME"):
        eff_user_cfg_path = _norm_path(eff_env["XDG_CONFIG_HOME"], home_dir=eff_home) / "dots" / "drift.json"
    else:
        eff_user_cfg_path = eff_home / ".config" / "dots" / "drift.json"

    repo_cfg = _read_json_dict(eff_repo / "configs" / "drift-policy.json")
    user_cfg = _read_json_dict(eff_user_cfg_path)

    eff_policy = str(user_cfg.get("policy") or repo_cfg.get("policy") or DEFAULT_POLICY).strip().lower()
    if eff_env.get("DOTS_DRIFT_POLICY"):
        eff_policy = str(eff_env["DOTS_DRIFT_POLICY"]).strip().lower()
    if policy is not None:
        eff_policy = str(policy).strip().lower()

    if no_sync or (_parse_bool(eff_env.get("DOTS_NO_SYNC")) is True):
        eff_policy = "off"

    if eff_policy not in VALID_POLICIES:
        raise ValueError(f"Invalid drift policy {eff_policy!r}; expected one of {', '.join(VALID_POLICIES)}")

    eff_dry_run = bool(
        dry_run
        or (_parse_bool(eff_env.get("DOTS_DRY_RUN")) is True)
        or (_parse_bool(user_cfg.get("dry_run")) is True)
    )
    eff_allow_dirty = bool(
        allow_dirty
        or (_parse_bool(eff_env.get("DOTS_ALLOW_DIRTY")) is True)
        or (_parse_bool(user_cfg.get("allow_dirty")) is True)
    )
    eff_quiet = bool(
        quiet
        or (_parse_bool(eff_env.get("DOTS_QUIET_DRIFT")) is True)
        or (_parse_bool(user_cfg.get("quiet")) is True)
    )

    raw_cd = (
        cooldown_seconds
        if cooldown_seconds is not None
        else (
            eff_env.get("DOTS_DRIFT_COOLDOWN_SECONDS")
            if eff_env.get("DOTS_DRIFT_COOLDOWN_SECONDS") not in (None, "")
            else user_cfg.get("cooldown_seconds", repo_cfg.get("cooldown_seconds", DEFAULT_COOLDOWN_SECONDS))
        )
    )
    try:
        eff_cooldown = max(0, int(raw_cd))
    except (TypeError, ValueError) as exc:
        raise ValueError(f"Invalid cooldown_seconds {raw_cd!r}") from exc

    repo_layers = repo_cfg.get("layers") if isinstance(repo_cfg.get("layers"), dict) else {}
    configs_layer = repo_layers.get("configs") if isinstance(repo_layers.get("configs"), dict) else {}
    manifest_rel = str(configs_layer.get("manifest") or "configs/manifest.tsv")
    profiles_rel = str(configs_layer.get("profiles") or "configs/profiles.tsv")

    if eff_env.get("DOTS_BACKUP_ROOT"):
        eff_backup_root = _norm_path(eff_env["DOTS_BACKUP_ROOT"], home_dir=eff_home)
    elif eff_env.get("XDG_DATA_HOME"):
        eff_backup_root = _norm_path(eff_env["XDG_DATA_HOME"], home_dir=eff_home) / "dotfiles-backups"
    else:
        eff_backup_root = eff_home / ".local" / "share" / "dotfiles-backups"

    return {
        "schema_version": SCHEMA_VERSION,
        "tool": TOOL_NAME,
        "repo_root": eff_repo,
        "home_dir": eff_home,
        "state_dir": eff_state,
        "cache_dir": eff_cache,
        "backup_root": eff_backup_root,
        "dots_config_file": eff_dots_cfg,
        "user_config_path": eff_user_cfg_path,
        "manifest_path": _norm_path(manifest_rel, home_dir=eff_home, base_dir=eff_repo),
        "profiles_path": _norm_path(profiles_rel, home_dir=eff_home, base_dir=eff_repo),
        "manifest_rel": manifest_rel,
        "profiles_rel": profiles_rel,
        "cli_profile": profile,
        "policy": eff_policy,
        "dry_run": eff_dry_run,
        "allow_dirty": eff_allow_dirty,
        "quiet": eff_quiet,
        "cooldown_seconds": eff_cooldown,
        "env": eff_env,
    }


def _collect_profile_items(
    cfg: dict[str, Any],
) -> tuple[str, str, tuple[str, ...], list[tuple[str, str, Path, Path]]]:
    repo_root: Path = cfg["repo_root"]
    home_dir: Path = cfg["home_dir"]
    profiles = load_profiles(cfg["profiles_path"])
    active_profile, profile_source = resolve_active_profile(
        profiles,
        cli_profile=cfg.get("cli_profile"),
        dots_config_file=cfg["dots_config_file"],
        env=cfg["env"],
    )
    comps = tuple(profiles[active_profile]["components"])
    comp_set = set(comps)
    rows = load_manifest_rows(cfg["manifest_path"])

    items: list[tuple[str, str, Path, Path]] = []
    for row in rows:
        if row["component"] not in comp_set:
            continue
        src_path = validate_safe_repo_source(repo_root, row["repo_rel"])
        dst_path = validate_safe_home_target(home_dir, row["target_rel"])
        items.append((row["repo_rel"], row["target_rel"], src_path, dst_path))

    if "konsole" in comp_set:
        cs_repo_dir = repo_root / "configs" / "konsole" / "colorschemes"
        if cs_repo_dir.is_dir():
            for cs_file in sorted(cs_repo_dir.glob("*.colorscheme")):
                if not cs_file.is_file():
                    continue
                repo_rel = f"configs/konsole/colorschemes/{cs_file.name}"
                target_rel = f".local/share/konsole/{cs_file.name}"
                src_path = validate_safe_repo_source(repo_root, repo_rel)
                dst_path = validate_safe_home_target(home_dir, target_rel)
                items.append((repo_rel, target_rel, src_path, dst_path))

    return active_profile, profile_source, comps, items


def _fingerprint_manifest(manifest: Mapping[str, str]) -> str | None:
    if not manifest:
        return None
    digest = hashlib.sha256()
    for rel in sorted(manifest):
        digest.update(f"{rel}\0{manifest[rel]}\n".encode("utf-8"))
    return digest.hexdigest()[:12]


def _parse_git_porcelain_z(raw: bytes) -> list[str]:
    paths: list[str] = []
    tokens = raw.split(b"\x00")
    i = 0
    while i < len(tokens):
        tok = tokens[i]
        if not tok:
            i += 1
            continue
        text = tok.decode("utf-8", errors="replace")
        if len(text) < 4:
            i += 1
            continue
        status_xy = text[:2]
        path_entry = text[3:]
        if not _is_ignored_rel(path_entry):
            paths.append(path_entry)
        if status_xy[0] in ("R", "C") or status_xy[1] in ("R", "C"):
            i += 2
        else:
            i += 1
    return sorted(dict.fromkeys(paths))


def inspect_git_state(repo_root: Path, managed_rel_paths: Sequence[str]) -> dict[str, Any]:
    try:
        inside = subprocess.run(
            ["git", "-C", str(repo_root), "rev-parse", "--is-inside-work-tree"],
            capture_output=True,
            text=True,
            timeout=3,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return {
            "git_available": False,
            "git_sha": None,
            "git_dirty": True,
            "managed_dirty": True,
            "managed_dirty_paths": [],
            "dirty_reason": "git_unavailable",
        }

    if inside.returncode != 0 or inside.stdout.strip().lower() != "true":
        return {
            "git_available": False,
            "git_sha": None,
            "git_dirty": True,
            "managed_dirty": True,
            "managed_dirty_paths": [],
            "dirty_reason": "git_unavailable",
        }

    try:
        sha_proc = subprocess.run(
            ["git", "-C", str(repo_root), "rev-parse", "--short", "HEAD"],
            capture_output=True,
            text=True,
            timeout=3,
            check=False,
        )
        git_sha = sha_proc.stdout.strip() or None if sha_proc.returncode == 0 else None

        global_proc = subprocess.run(
            ["git", "-C", str(repo_root), "status", "--porcelain", "-z", "--untracked-files=all"],
            capture_output=True,
            timeout=3,
            check=False,
        )
        if global_proc.returncode != 0:
            raise OSError("git status failed")
        global_dirty_paths = _parse_git_porcelain_z(global_proc.stdout)

        scoped_paths = sorted({p for p in managed_rel_paths if p})
        managed_dirty_paths: list[str] = []
        if scoped_paths:
            scoped_proc = subprocess.run(
                [
                    "git",
                    "-C",
                    str(repo_root),
                    "status",
                    "--porcelain",
                    "-z",
                    "--untracked-files=all",
                    "--",
                    *scoped_paths,
                ],
                capture_output=True,
                timeout=3,
                check=False,
            )
            if scoped_proc.returncode != 0:
                raise OSError("scoped git status failed")
            managed_dirty_paths = _parse_git_porcelain_z(scoped_proc.stdout)
    except (OSError, subprocess.SubprocessError):
        return {
            "git_available": True,
            "git_sha": None,
            "git_dirty": True,
            "managed_dirty": True,
            "managed_dirty_paths": [],
            "dirty_reason": "git_unavailable",
        }

    managed_dirty = bool(managed_dirty_paths)
    return {
        "git_available": True,
        "git_sha": git_sha,
        "git_dirty": bool(global_dirty_paths),
        "managed_dirty": managed_dirty,
        "managed_dirty_paths": managed_dirty_paths,
        "dirty_reason": "managed_paths_dirty" if managed_dirty else None,
    }


def _stamps_path(state_dir: Path) -> Path:
    return state_dir / "release-stamps.json"


def read_release_stamp(state_dir: Path, profile_name: str) -> dict[str, Any] | None:
    data = _read_json_dict(_stamps_path(state_dir))
    profiles = data.get("profiles") if isinstance(data.get("profiles"), dict) else {}
    if isinstance(profiles.get(profile_name), dict):
        return dict(profiles[profile_name])
    layers = data.get("layers") if isinstance(data.get("layers"), dict) else {}
    cfg_stamp = layers.get("configs")
    if isinstance(cfg_stamp, dict):
        stamp_prof = cfg_stamp.get("profile")
        if not stamp_prof or stamp_prof == profile_name:
            return dict(cfg_stamp)
    return None


def write_release_stamp(
    state_dir: Path,
    *,
    profile_name: str,
    fingerprint: str,
    git_sha: str | None,
    git_dirty: bool,
    deployed_at: str | None = None,
) -> dict[str, Any]:
    path = _stamps_path(state_dir)
    existing = _read_json_dict(path)
    layers = dict(existing.get("layers")) if isinstance(existing.get("layers"), dict) else {}
    profiles = dict(existing.get("profiles")) if isinstance(existing.get("profiles"), dict) else {}
    entry = {
        "profile": profile_name,
        "fingerprint": fingerprint,
        "git_sha": git_sha,
        "git_dirty": bool(git_dirty),
        "deployed_at": deployed_at or _utc_now_iso(),
    }
    layers["configs"] = entry
    profiles[profile_name] = entry
    _atomic_write_json(
        path,
        {
            "schema_version": SCHEMA_VERSION,
            "tool": TOOL_NAME,
            "layers": layers,
            "profiles": profiles,
        },
        mode=0o600,
    )
    return entry


def evaluate_drift(
    *,
    cfg: dict[str, Any] | None = None,
    **cfg_kwargs: Any,
) -> dict[str, Any]:
    eff_cfg = cfg if cfg is not None else load_effective_config(**cfg_kwargs)
    repo_root: Path = eff_cfg["repo_root"]
    home_dir: Path = eff_cfg["home_dir"]
    state_dir: Path = eff_cfg["state_dir"]
    display_repo = _display_repo_path(repo_root, home_dir)

    active_profile = "unknown"
    profile_source = "unknown"
    comps: tuple[str, ...] = ()
    items: list[tuple[str, str, Path, Path]] = []
    error_msg: str | None = None

    try:
        active_profile, profile_source, comps, items = _collect_profile_items(eff_cfg)
    except (DriftSafetyError, OSError, ValueError) as exc:
        error_msg = str(exc)

    managed_paths = [eff_cfg["manifest_rel"], eff_cfg["profiles_rel"], "configs/drift-policy.json"]
    managed_paths.extend(repo_rel for repo_rel, _, _, _ in items)
    if "konsole" in comps:
        managed_paths.append("configs/konsole/colorschemes")
    git_state = inspect_git_state(repo_root, managed_paths)

    src_manifest: dict[str, str] = {}
    dst_manifest: dict[str, str] = {}
    if error_msg is None:
        for repo_rel, _target_rel, src_path, dst_path in items:
            try:
                if not src_path.is_file():
                    raise FileNotFoundError(f"Missing repository source file: {repo_rel}")
                src_manifest[repo_rel] = hashlib.sha256(src_path.read_bytes()).hexdigest()
                if dst_path.is_file():
                    dst_manifest[repo_rel] = hashlib.sha256(dst_path.read_bytes()).hexdigest()
            except (DriftSafetyError, OSError) as exc:
                error_msg = str(exc)
                break

    src_fp = _fingerprint_manifest(src_manifest) if error_msg is None else None
    dst_fp = _fingerprint_manifest(dst_manifest) if error_msg is None else None

    added = sorted(set(src_manifest) - set(dst_manifest)) if error_msg is None else []
    modified = (
        sorted(k for k in (set(src_manifest) & set(dst_manifest)) if src_manifest[k] != dst_manifest[k])
        if error_msg is None
        else []
    )
    removed: list[str] = []

    release = read_release_stamp(state_dir, active_profile) if error_msg is None else None

    if error_msg is not None:
        layer_status = "error"
    elif dst_fp is None or src_fp != dst_fp or added or modified:
        layer_status = "drift"
    elif not isinstance(release, dict) or release.get("fingerprint") != dst_fp:
        layer_status = "legacy"
    else:
        layer_status = "ok"

    if layer_status == "ok":
        action = ""
    elif layer_status == "error":
        action = f"make -C {display_repo} doctor"
    else:
        action = f"dots --profile {active_profile} apply"

    layer_payload: dict[str, Any] = {
        "name": "configs",
        "status": layer_status,
        "profile": active_profile,
        "components": list(comps),
        "source": str(repo_root / "configs"),
        "target": str(home_dir),
        "source_fingerprint": src_fp,
        "installed_fingerprint": dst_fp,
        "files_count": len(items),
        "diff": {
            "added": added,
            "removed": removed,
            "modified": modified,
        },
        "release": release,
        "action": action,
    }
    if error_msg is not None:
        layer_payload["error"] = error_msg

    policy = str(eff_cfg["policy"])
    effective_policy = policy
    degraded_reason: str | None = None
    if policy == "auto" and git_state["managed_dirty"] and not eff_cfg["allow_dirty"]:
        effective_policy = "warn"
        degraded_reason = str(git_state.get("dirty_reason") or "managed_paths_dirty")

    return {
        "schema_version": SCHEMA_VERSION,
        "contract": CONTRACT_ID,
        "tool": TOOL_NAME,
        "profile": active_profile,
        "profile_source": profile_source,
        "status": layer_status,
        "policy": policy,
        "effective_policy": effective_policy,
        "degraded_reason": degraded_reason,
        "dry_run": bool(eff_cfg["dry_run"]),
        "action": action,
        "checked_at": _utc_now_iso(),
        "repo": {
            "root": str(repo_root),
            "git_sha": git_state["git_sha"],
            "git_dirty": bool(git_state["git_dirty"]),
            "managed_dirty": bool(git_state["managed_dirty"]),
            "managed_dirty_paths": list(git_state["managed_dirty_paths"]),
        },
        "layers": [layer_payload],
    }


def sync_layers(
    *,
    force: bool = False,
    cfg: dict[str, Any] | None = None,
    **cfg_kwargs: Any,
) -> dict[str, Any]:
    eff_cfg = cfg if cfg is not None else load_effective_config(**cfg_kwargs)
    report = evaluate_drift(cfg=eff_cfg)
    repo_info = report["repo"]
    managed_dirty = bool(repo_info["managed_dirty"])
    dirty_blocked = managed_dirty and not eff_cfg["allow_dirty"]

    if eff_cfg["dry_run"]:
        layer_st = report["layers"][0]["status"]
        report["synced"] = False
        report["synced_layers"] = []
        report["planned_layers"] = ["configs"] if (force or layer_st in ("drift", "legacy")) else []
        return report

    if dirty_blocked:
        report["effective_policy"] = "warn"
        if not report.get("degraded_reason"):
            report["degraded_reason"] = (
                "git_unavailable" if not repo_info.get("managed_dirty_paths") else "managed_paths_dirty"
            )
        report["synced"] = False
        report["synced_layers"] = []
        return report

    if report["status"] == "error":
        report["synced"] = False
        report["synced_layers"] = []
        return report

    if report["status"] == "ok" and not force:
        report["synced"] = False
        report["synced_layers"] = []
        return report

    home_dir: Path = eff_cfg["home_dir"]
    state_dir: Path = eff_cfg["state_dir"]
    backup_root: Path = eff_cfg["backup_root"]
    active_profile, _, _, items = _collect_profile_items(eff_cfg)

    ts = dt.datetime.now().strftime("%Y%m%d_%H%M%S")
    backup_dir = backup_root / ts

    src_manifest: dict[str, str] = {}
    synced_errors: list[str] = []
    try:
        for repo_rel, target_rel, src_path, dst_path in items:
            validate_safe_home_target(home_dir, target_rel)
            raw = src_path.read_bytes()
            src_manifest[repo_rel] = hashlib.sha256(raw).hexdigest()
            dst_bytes = dst_path.read_bytes() if dst_path.is_file() else None
            if dst_bytes != raw:
                if dst_path.is_file():
                    bkp_path = backup_dir / target_rel
                    bkp_path.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(dst_path, bkp_path)
                dst_path.parent.mkdir(parents=True, exist_ok=True)
                fd, tmp_name = tempfile.mkstemp(prefix=f".{dst_path.name}.", suffix=".tmp", dir=str(dst_path.parent))
                tmp_path = Path(tmp_name)
                try:
                    with os.fdopen(fd, "wb") as fh:
                        fh.write(raw)
                    os.chmod(tmp_path, src_path.stat().st_mode & 0o777)
                    os.replace(tmp_path, dst_path)
                finally:
                    if tmp_path.exists():
                        tmp_path.unlink(missing_ok=True)

        src_fp = _fingerprint_manifest(src_manifest)
        if src_fp:
            write_release_stamp(
                state_dir,
                profile_name=active_profile,
                fingerprint=src_fp,
                git_sha=repo_info["git_sha"],
                git_dirty=bool(repo_info["git_dirty"]),
            )
    except (DriftSafetyError, OSError) as exc:
        synced_errors.append(str(exc))

    final_report = evaluate_drift(cfg=eff_cfg)
    if synced_errors:
        final_report["status"] = "error"
        final_report["layers"][0]["status"] = "error"
        final_report["layers"][0]["error"] = synced_errors[0]
        final_report["synced"] = False
        final_report["synced_layers"] = []
    else:
        final_report["synced"] = True
        final_report["synced_layers"] = ["configs"]
    return final_report


def stamp_layers(*, cfg: dict[str, Any] | None = None, **cfg_kwargs: Any) -> dict[str, Any]:
    eff_cfg = cfg if cfg is not None else load_effective_config(**cfg_kwargs)
    report = evaluate_drift(cfg=eff_cfg)
    layer = report["layers"][0]
    installed_fp = layer.get("installed_fingerprint")
    if layer["status"] == "error" or not installed_fp:
        report["stamped_layers"] = []
        if layer["status"] != "error":
            report["status"] = "error"
            layer["status"] = "error"
            layer["error"] = "Target configs are not installed yet."
        return report

    write_release_stamp(
        eff_cfg["state_dir"],
        profile_name=report["profile"],
        fingerprint=str(installed_fp),
        git_sha=report["repo"]["git_sha"],
        git_dirty=bool(report["repo"]["git_dirty"]),
    )
    final_report = evaluate_drift(cfg=eff_cfg)
    final_report["stamped_layers"] = ["configs"]
    return final_report


def _cooldown_signature(report: Mapping[str, Any]) -> str:
    layer = (report.get("layers") or [{}])[0]
    return (
        f"{report.get('status')}|{report.get('profile')}:"
        f"{layer.get('source_fingerprint')}:{layer.get('installed_fingerprint')}"
    )


def _should_emit_with_cooldown(
    cache_dir: Path,
    signature: str,
    cooldown_seconds: int,
    *,
    now: float | None = None,
) -> bool:
    if cooldown_seconds <= 0:
        return True
    ts_now = time.time() if now is None else float(now)
    cd_path = cache_dir / "drift-cooldown.json"
    prev = _read_json_dict(cd_path)
    if prev.get("signature") == signature:
        try:
            last_ts = float(prev.get("emitted_at", 0.0))
            if (ts_now - last_ts) < cooldown_seconds:
                return False
        except (TypeError, ValueError):
            pass
    try:
        _atomic_write_json(cd_path, {"signature": signature, "emitted_at": ts_now}, mode=0o600)
    except OSError:
        pass
    return True


def format_stderr_oneline(report: Mapping[str, Any], *, note: str | None = None) -> str:
    eff_policy = str(report.get("effective_policy") or report.get("policy") or DEFAULT_POLICY)
    degraded = report.get("degraded_reason")
    policy_tag = f"{eff_policy}(degraded:{degraded})" if degraded else eff_policy
    layer = (report.get("layers") or [{}])[0]
    sfp = layer.get("source_fingerprint") or "none"
    dfp = layer.get("installed_fingerprint") or "missing"
    st = layer.get("status")
    if st == "drift":
        layer_txt = f"configs({sfp}!={dfp})"
    elif st == "legacy":
        layer_txt = f"configs(legacy:{dfp})"
    elif st == "error":
        layer_txt = "configs(error)"
    else:
        layer_txt = "none"

    action = str(report.get("action") or "").replace("\r", " ").replace("\n", " ").strip()
    line = f"[dots drift] profile={report.get('profile')} status={report.get('status')} policy={policy_tag} layers={layer_txt}"
    if note:
        line += f" note={note.replace(chr(13), ' ').replace(chr(10), ' ').strip()}"
    if action:
        line += f' action="{action}"'
    return line.replace("\r", " ").replace("\n", " ")


def run_operational_drift_guard(
    args: argparse.Namespace | None = None,
    *,
    stderr: Any = None,
    now: float | None = None,
    **cfg_kwargs: Any,
) -> int:
    err_stream = stderr if stderr is not None else sys.stderr
    cli_policy = getattr(args, "policy", None) if args is not None else None
    if cli_policy is None and args is not None:
        cli_policy = getattr(args, "drift_policy", None)
    cli_no_sync = bool(getattr(args, "no_sync", False)) if args is not None else False
    cli_dry_run = bool(getattr(args, "dry_run", False)) if args is not None else False
    cli_allow_dirty = bool(getattr(args, "allow_dirty", False)) if args is not None else False
    cli_profile = getattr(args, "profile", None) if args is not None else None

    try:
        cfg = load_effective_config(
            profile=cli_profile,
            policy=cli_policy,
            no_sync=cli_no_sync,
            dry_run=cli_dry_run,
            allow_dirty=cli_allow_dirty,
            **cfg_kwargs,
        )
    except ValueError as exc:
        err_stream.write(f"[dots drift] status=error policy=invalid detail={exc}\n".replace("\r", " "))
        return 2

    if cfg["policy"] == "off":
        return 0

    report = evaluate_drift(cfg=cfg)
    status = report["status"]
    if status == "ok":
        return 0

    policy = cfg["policy"]
    if policy == "block":
        if status in ("drift", "error"):
            err_stream.write(format_stderr_oneline(report, note="blocked") + "\n")
            return 2
        if not cfg["quiet"]:
            sig = _cooldown_signature(report)
            if _should_emit_with_cooldown(cfg["cache_dir"], sig, cfg["cooldown_seconds"], now=now):
                err_stream.write(format_stderr_oneline(report) + "\n")
        return 0

    if policy == "auto":
        if cfg["dry_run"]:
            if not cfg["quiet"]:
                sig = _cooldown_signature(report)
                if _should_emit_with_cooldown(cfg["cache_dir"], sig, cfg["cooldown_seconds"], now=now):
                    err_stream.write(format_stderr_oneline(report, note="dry-run") + "\n")
            return 0

        synced_report = sync_layers(cfg=cfg)
        if synced_report.get("synced"):
            if not cfg["quiet"]:
                err_stream.write(format_stderr_oneline(synced_report, note="auto-synced:configs") + "\n")
            return 0
        if synced_report.get("degraded_reason") or synced_report.get("status") != "ok":
            if not cfg["quiet"]:
                sig = _cooldown_signature(synced_report)
                if _should_emit_with_cooldown(cfg["cache_dir"], sig, cfg["cooldown_seconds"], now=now):
                    err_stream.write(format_stderr_oneline(synced_report) + "\n")
        return 0

    if not cfg["quiet"]:
        sig = _cooldown_signature(report)
        if _should_emit_with_cooldown(cfg["cache_dir"], sig, cfg["cooldown_seconds"], now=now):
            err_stream.write(format_stderr_oneline(report) + "\n")
    return 0


def format_human_report(report: Mapping[str, Any]) -> str:
    layer = (report.get("layers") or [{}])[0]
    diff = layer.get("diff") or {}
    rel = layer.get("release") or {}
    lines = [
        (
            f"[dots drift] profile={report['profile']} ({report['profile_source']}) "
            f"status={report['status']} policy={report['policy']} (effective={report['effective_policy']})"
            + (f" degraded={report['degraded_reason']}" if report.get("degraded_reason") else "")
            + (" dry_run=true" if report.get("dry_run") else "")
        ),
        (
            f"  - configs: {layer.get('status')} | "
            f"src={layer.get('source_fingerprint') or 'none'} "
            f"dst={layer.get('installed_fingerprint') or 'missing'} | "
            f"files={layer.get('files_count', 0)} "
            f"stamp={rel.get('fingerprint') or 'none'}"
        ),
    ]
    if any(diff.get(k) for k in ("added", "removed", "modified")):
        lines.append(
            f"    diff: +={len(diff.get('added', []))} "
            f"-={len(diff.get('removed', []))} "
            f"~={len(diff.get('modified', []))}"
        )
    if layer.get("error"):
        lines.append(f"    error: {layer['error']}")
    if report.get("action"):
        lines.append(f"  action: {report['action']}")
    return "\n".join(lines)


def _add_common_flags(sub: argparse.ArgumentParser) -> None:
    sub.add_argument("--json", dest="as_json", action="store_true", help="Emit Sync/Drift Contract v1 JSON to stdout.")
    sub.add_argument("--profile", default=None, help="Override machine profile (desktop|wsl|server|minimal).")
    sub.add_argument(
        "--policy",
        "--drift-policy",
        dest="policy",
        choices=VALID_POLICIES,
        default=None,
        help="Override Sync/Drift policy (auto|warn|block|off).",
    )
    sub.add_argument("--no-sync", action="store_true", help="Force policy=off.")
    sub.add_argument("--dry-run", action="store_true", help="Preview changes without touching host files.")
    sub.add_argument("--allow-dirty", action="store_true", help="Allow auto-sync even when managed repo paths are dirty.")
    sub.add_argument("--quiet-drift", action="store_true", help="Suppress non-blocking stderr warnings.")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="dots_drift",
        description="Sync/Drift Contract v1 controller for berndof/dotfiles.",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_status = sub.add_parser("status", help="Inspect Sync/Drift status for the active profile.")
    _add_common_flags(p_status)
    p_status.add_argument("--fail-on-drift", action="store_true", help="Exit 2 when drift is detected.")

    p_doctor = sub.add_parser("doctor", help="Diagnose (and auto-sync if policy=auto) active profile configs.")
    _add_common_flags(p_doctor)

    p_sync = sub.add_parser("sync", help="Synchronize active profile configs to home directory.")
    _add_common_flags(p_sync)
    p_sync.add_argument("--force", action="store_true", help="Force re-sync even if status is ok.")

    p_stamp = sub.add_parser("stamp", help="Record release stamp from currently installed profile configs.")
    _add_common_flags(p_stamp)

    p_guard = sub.add_parser("guard", help="Run operational 1-line stderr drift guard.")
    _add_common_flags(p_guard)

    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(list(argv) if argv is not None else None)

    if args.command == "guard":
        return run_operational_drift_guard(args, quiet=bool(args.quiet_drift))

    try:
        cfg = load_effective_config(
            profile=args.profile,
            policy=args.policy,
            no_sync=bool(args.no_sync),
            dry_run=bool(args.dry_run),
            allow_dirty=bool(args.allow_dirty),
            quiet=bool(args.quiet_drift),
        )
    except ValueError as exc:
        sys.stderr.write(f"[dots drift] {exc}\n")
        return 1

    cmd = args.command
    if cmd == "status":
        report = evaluate_drift(cfg=cfg)
        if args.as_json:
            print(json.dumps(report, ensure_ascii=False, indent=2))
        else:
            print(format_human_report(report))
        if report["status"] == "error":
            return 1
        if report["status"] == "drift" and (args.fail_on_drift or cfg["policy"] == "block"):
            return 2
        return 0

    if cmd == "doctor":
        report = evaluate_drift(cfg=cfg)
        if cfg["policy"] == "auto" and report["status"] in ("drift", "legacy") and not cfg["dry_run"]:
            report = sync_layers(cfg=cfg)
        if args.as_json:
            print(json.dumps(report, ensure_ascii=False, indent=2))
        else:
            print(format_human_report(report))
        if report["status"] == "error":
            return 1
        if report["status"] == "drift":
            return 2
        return 0

    if cmd == "sync":
        if cfg["policy"] == "off":
            report = evaluate_drift(cfg=cfg)
            report["synced"] = False
            report["synced_layers"] = []
        else:
            report = sync_layers(force=bool(args.force), cfg=cfg)
        if args.as_json:
            print(json.dumps(report, ensure_ascii=False, indent=2))
        else:
            print(format_human_report(report))
        if report["status"] == "error":
            return 1
        if cfg["policy"] == "off" or cfg["dry_run"]:
            return 0
        if report.get("degraded_reason") and not report.get("synced"):
            return 2
        if report["status"] == "drift":
            return 2
        return 0

    if cmd == "stamp":
        report = stamp_layers(cfg=cfg)
        if args.as_json:
            print(json.dumps(report, ensure_ascii=False, indent=2))
        else:
            print(format_human_report(report))
        return 1 if report["status"] == "error" else 0

    parser.print_help()
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
