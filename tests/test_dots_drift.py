#!/usr/bin/env python3
"""Isolated unit and CLI integration tests for dotfiles Sync/Drift Contract v1."""

from __future__ import annotations

import argparse
import io
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

REAL_REPO_ROOT = Path(__file__).resolve().parent.parent
TOOLS_DIR = REAL_REPO_ROOT / "tools"
if str(TOOLS_DIR) not in sys.path:
    sys.path.insert(0, str(TOOLS_DIR))

import dots_drift  # noqa: E402

HEX12_RE = re.compile(r"^[0-9a-f]{12}$")


def _git(repo: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", "-C", str(repo), *args],
        capture_output=True,
        text=True,
        check=True,
    )


def _create_isolated_repo(root: Path, *, init_git: bool = True) -> dict[str, Path]:
    home_dir = root / "home"
    repo_root = root / "dotfiles"
    home_dir.mkdir(parents=True)
    (repo_root / "bin").mkdir(parents=True)
    (repo_root / "tools").mkdir(parents=True)
    (repo_root / "configs" / "zsh").mkdir(parents=True)
    (repo_root / "configs" / "prompts").mkdir(parents=True)
    (repo_root / "configs" / "micro").mkdir(parents=True)
    (repo_root / "configs" / "konsole" / "colorschemes").mkdir(parents=True)

    shutil.copy2(REAL_REPO_ROOT / "bin" / "dots", repo_root / "bin" / "dots")
    os.chmod(repo_root / "bin" / "dots", 0o755)
    shutil.copy2(REAL_REPO_ROOT / "tools" / "dots_drift.py", repo_root / "tools" / "dots_drift.py")
    shutil.copy2(REAL_REPO_ROOT / "configs" / "drift-policy.json", repo_root / "configs" / "drift-policy.json")

    (repo_root / "configs" / "profiles.tsv").write_text(
        "# Profile\tComponents\tBootstrapFlags\tCheckFonts\tDescription\n"
        "desktop\tzsh,p10k,konsole,prompts,micro\tpackages,cli,fonts,apply\t1\tDesktop\n"
        "server\tzsh,p10k,prompts,micro\tpackages,cli,apply\t0\tServer\n"
        "minimal\tzsh,p10k,micro\tcli,apply\t0\tMinimal\n",
        encoding="utf-8",
    )
    (repo_root / "configs" / "manifest.tsv").write_text(
        "# Component\tRepoPath\tTargetPath\tDescription\n"
        "zsh\tconfigs/zsh/.zshrc\t.zshrc\tZsh config\n"
        "p10k\tconfigs/zsh/.p10k.zsh\t.p10k.zsh\tP10k config\n"
        "konsole\tconfigs/konsole/konsolerc\t.config/konsolerc\tKonsole rc\n"
        "prompts\tconfigs/prompts/starship.toml\t.config/starship.toml\tStarship\n"
        "micro\tconfigs/micro/settings.json\t.config/micro/settings.json\tMicro\n",
        encoding="utf-8",
    )

    (repo_root / "configs" / "zsh" / ".zshrc").write_text("export ZSH_OK=1\n", encoding="utf-8")
    (repo_root / "configs" / "zsh" / ".p10k.zsh").write_text("# p10k\n", encoding="utf-8")
    (repo_root / "configs" / "konsole" / "konsolerc").write_text("[General]\n", encoding="utf-8")
    (repo_root / "configs" / "konsole" / "colorschemes" / "Solarized.colorscheme").write_text("[Background]\n", encoding="utf-8")
    (repo_root / "configs" / "prompts" / "starship.toml").write_text("add_newline = false\n", encoding="utf-8")
    (repo_root / "configs" / "micro" / "settings.json").write_text('{"tabsize": 2}\n', encoding="utf-8")
    (repo_root / "README.md").write_text("# dotfiles\n", encoding="utf-8")

    if init_git:
        _git(repo_root, "init")
        _git(repo_root, "config", "user.name", "Test User")
        _git(repo_root, "config", "user.email", "test@example.com")
        _git(repo_root, "add", ".")
        _git(repo_root, "commit", "-m", "initial")

    return {
        "home_dir": home_dir,
        "repo_root": repo_root,
        "state_dir": home_dir / ".local" / "state" / "dots",
        "cache_dir": home_dir / ".cache" / "dots",
        "dots_bin": repo_root / "bin" / "dots",
    }


def _env_for(ws: dict[str, Path], **extra: str) -> dict[str, str]:
    env = {
        "HOME": str(ws["home_dir"]),
        "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
        "DOTS_REPO_ROOT": str(ws["repo_root"]),
        "DOTS_HOME": str(ws["home_dir"]),
        "DOTS_STATE_DIR": str(ws["state_dir"]),
        "DOTS_CACHE_DIR": str(ws["cache_dir"]),
        "DOTS_CONFIG_FILE": str(ws["home_dir"] / ".config" / "dots" / "config"),
        "DOTS_DRIFT_CONFIG": str(ws["home_dir"] / ".config" / "dots" / "drift.json"),
        "NO_COLOR": "1",
    }
    for key in (
        "DOTS_PROFILE",
        "DOTS_DRIFT_POLICY",
        "DOTS_NO_SYNC",
        "DOTS_DRY_RUN",
        "DOTS_ALLOW_DIRTY",
        "DOTS_QUIET_DRIFT",
    ):
        env.pop(key, None)
    env.update(extra)
    return env


class TestDotsSyncDriftContractV1(unittest.TestCase):
    def test_profile_scoping_drift_legacy_ok_and_error(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ws = _create_isolated_repo(Path(tmp))
            env = _env_for(ws, DOTS_PROFILE="server")

            # Missing targets -> drift scoped strictly to server (4 files, no konsole)
            rep_miss = dots_drift.evaluate_drift(env=env)
            self.assertEqual(rep_miss["contract"], "sync-drift/v1")
            self.assertEqual(rep_miss["tool"], "dots")
            self.assertEqual(rep_miss["profile"], "server")
            self.assertEqual(rep_miss["status"], "drift")
            layer = rep_miss["layers"][0]
            self.assertEqual(layer["files_count"], 4)
            self.assertRegex(str(layer["source_fingerprint"]), HEX12_RE)
            self.assertEqual(len(layer["diff"]["added"]), 4)
            self.assertNotIn("configs/konsole/konsolerc", layer["diff"]["added"])

            # Desktop includes konsole + Solarized.colorscheme (6 files)
            rep_desk = dots_drift.evaluate_drift(env=_env_for(ws, DOTS_PROFILE="desktop"))
            self.assertEqual(rep_desk["layers"][0]["files_count"], 6)
            self.assertIn("configs/konsole/colorschemes/Solarized.colorscheme", rep_desk["layers"][0]["diff"]["added"])

            # Sync server profile -> ok + atomic 0600 release-stamps.json
            rep_sync = dots_drift.sync_layers(env=env)
            self.assertTrue(rep_sync["synced"])
            self.assertEqual(rep_sync["status"], "ok")
            self.assertFalse((ws["home_dir"] / ".config" / "konsolerc").exists())
            stamp_file = ws["state_dir"] / "release-stamps.json"
            self.assertTrue(stamp_file.is_file())
            self.assertEqual(stat.S_IMODE(stamp_file.stat().st_mode), 0o600)

            # Removing stamp with identical installed files -> legacy; stamp restores ok
            stamp_file.unlink()
            rep_leg = dots_drift.evaluate_drift(env=env)
            self.assertEqual(rep_leg["status"], "legacy")
            self.assertEqual(
                rep_leg["layers"][0]["source_fingerprint"],
                rep_leg["layers"][0]["installed_fingerprint"],
            )
            rep_st = dots_drift.stamp_layers(env=env)
            self.assertEqual(rep_st["status"], "ok")

            # 1-byte edit on ~/.zshrc -> drift with modified=["configs/zsh/.zshrc"]
            (ws["home_dir"] / ".zshrc").write_text("export ZSH_OK=0\n", encoding="utf-8")
            rep_mod = dots_drift.evaluate_drift(env=env)
            self.assertEqual(rep_mod["status"], "drift")
            self.assertEqual(rep_mod["layers"][0]["diff"]["modified"], ["configs/zsh/.zshrc"])

            # Missing source file in repo -> error
            (ws["repo_root"] / "configs" / "zsh" / ".zshrc").unlink()
            rep_err = dots_drift.evaluate_drift(env=env)
            self.assertEqual(rep_err["status"], "error")

    def test_policies_precedence_cooldown_quiet_dry_run_and_dirty_guard(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ws = _create_isolated_repo(Path(tmp))
            cfg_dir = ws["home_dir"] / ".config" / "dots"
            cfg_dir.mkdir(parents=True)
            (cfg_dir / "drift.json").write_text(json.dumps({"policy": "block"}) + "\n", encoding="utf-8")

            env = _env_for(ws, DOTS_PROFILE="minimal")
            self.assertEqual(dots_drift.load_effective_config(env=env)["policy"], "block")
            self.assertEqual(
                dots_drift.load_effective_config(env={**env, "DOTS_DRIFT_POLICY": "auto"})["policy"],
                "auto",
            )
            self.assertEqual(
                dots_drift.load_effective_config(env={**env, "DOTS_DRIFT_POLICY": "auto"}, policy="warn")["policy"],
                "warn",
            )
            self.assertEqual(
                dots_drift.load_effective_config(env={**env, "DOTS_DRIFT_POLICY": "block"}, no_sync=True)["policy"],
                "off",
            )

            (cfg_dir / "drift.json").unlink()

            # warn: 1 line on stderr, cooldown suppresses repeat, fingerprint change busts cooldown
            err1 = io.StringIO()
            rc1 = dots_drift.run_operational_drift_guard(stderr=err1, now=1000.0, env=env)
            self.assertEqual(rc1, 0)
            self.assertEqual(len(err1.getvalue().splitlines()), 1)
            self.assertIn("[dots drift]", err1.getvalue())

            err2 = io.StringIO()
            rc2 = dots_drift.run_operational_drift_guard(stderr=err2, now=1100.0, env=env)
            self.assertEqual(rc2, 0)
            self.assertEqual(err2.getvalue(), "")

            (ws["repo_root"] / "configs" / "zsh" / ".zshrc").write_text("export ZSH_OK=2\n", encoding="utf-8")
            err3 = io.StringIO()
            rc3 = dots_drift.run_operational_drift_guard(stderr=err3, now=1105.0, env=env)
            self.assertEqual(rc3, 0)
            self.assertEqual(len(err3.getvalue().splitlines()), 1)
            _git(ws["repo_root"], "add", "configs/zsh/.zshrc")
            _git(ws["repo_root"], "commit", "-m", "update zshrc")

            # DOTS_QUIET_DRIFT=1 silences warn, never block
            err_q = io.StringIO()
            self.assertEqual(
                dots_drift.run_operational_drift_guard(stderr=err_q, now=9999.0, env={**env, "DOTS_QUIET_DRIFT": "1"}),
                0,
            )
            self.assertEqual(err_q.getvalue(), "")

            err_blk = io.StringIO()
            self.assertEqual(
                dots_drift.run_operational_drift_guard(
                    stderr=err_blk,
                    env={**env, "DOTS_DRIFT_POLICY": "block", "DOTS_QUIET_DRIFT": "1"},
                ),
                2,
            )
            self.assertIn("note=blocked", err_blk.getvalue())

            # --no-sync skips completely
            err_ns = io.StringIO()
            self.assertEqual(
                dots_drift.run_operational_drift_guard(
                    argparse.Namespace(no_sync=True, policy="block", dry_run=False, allow_dirty=False, profile="minimal"),
                    stderr=err_ns,
                    env=env,
                ),
                0,
            )
            self.assertEqual(err_ns.getvalue(), "")

            # dry-run writes zero files
            rep_dry = dots_drift.sync_layers(dry_run=True, env=env)
            self.assertTrue(rep_dry["dry_run"])
            self.assertFalse(rep_dry["synced"])
            self.assertFalse((ws["home_dir"] / ".zshrc").exists())

            # Dirty file OUTSIDE active minimal profile (README.md and konsole/konsolerc) -> auto sync proceeds
            (ws["repo_root"] / "README.md").write_text("unrelated edit\n", encoding="utf-8")
            (ws["repo_root"] / "configs" / "konsole" / "konsolerc").write_text("[DirtyKonsole]\n", encoding="utf-8")
            err_auto = io.StringIO()
            rc_auto = dots_drift.run_operational_drift_guard(
                stderr=err_auto,
                env={**env, "DOTS_DRIFT_POLICY": "auto"},
            )
            self.assertEqual(rc_auto, 0)
            self.assertTrue((ws["home_dir"] / ".zshrc").is_file())
            self.assertIn("auto-synced:configs", err_auto.getvalue())

            # Dirty file INSIDE active minimal profile -> auto degrades to warn without overwriting
            (ws["repo_root"] / "configs" / "zsh" / ".zshrc").write_text("export DIRTY=1\n", encoding="utf-8")
            err_dirty = io.StringIO()
            rc_dirty = dots_drift.run_operational_drift_guard(
                stderr=err_dirty,
                now=20000.0,
                env={**env, "DOTS_DRIFT_POLICY": "auto"},
            )
            self.assertEqual(rc_dirty, 0)
            self.assertIn("degraded:managed_paths_dirty", err_dirty.getvalue())
            self.assertNotIn("DIRTY=1", (ws["home_dir"] / ".zshrc").read_text(encoding="utf-8"))

            # --allow-dirty overrides and stamps git_dirty=True
            rep_forced = dots_drift.sync_layers(allow_dirty=True, env=env)
            self.assertTrue(rep_forced["synced"])
            self.assertTrue(dots_drift.read_release_stamp(ws["state_dir"], "minimal")["git_dirty"])

        # Non-git repo fails closed (git_unavailable)
        with tempfile.TemporaryDirectory() as tmp_nogit:
            ws_ng = _create_isolated_repo(Path(tmp_nogit), init_git=False)
            rep_ng = dots_drift.sync_layers(env=_env_for(ws_ng, DOTS_PROFILE="minimal"))
            self.assertFalse(rep_ng["synced"])
            self.assertEqual(rep_ng["degraded_reason"], "git_unavailable")
            self.assertFalse((ws_ng["home_dir"] / ".zshrc").exists())

    def test_security_guards_symlinks_secrets_and_antigravity_dirs(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ws = _create_isolated_repo(Path(tmp))
            env = _env_for(ws, DOTS_PROFILE="minimal")

            # Symlink target file refused
            outside = Path(tmp) / "outside.txt"
            outside.write_text("secret\n", encoding="utf-8")
            (ws["home_dir"] / ".zshrc").symlink_to(outside)
            rep_sym = dots_drift.evaluate_drift(env=env)
            self.assertEqual(rep_sym["status"], "error")
            (ws["home_dir"] / ".zshrc").unlink()

            # Traversal / sensitive / Antigravity dir targets rejected
            for bad_rel in (
                "../escape",
                ".env",
                "keys/prod.key",
                ".gemini/antigravity/foo",
                ".gemini/antigravity-cli/settings.json",
            ):
                with self.assertRaises(dots_drift.DriftSafetyError):
                    dots_drift.validate_safe_home_target(ws["home_dir"], bad_rel)

            # Never calls sudo during sync
            real_run = subprocess.run
            calls: list[list[str]] = []

            def _spy(cmd, *args, **kwargs):
                calls.append([str(x) for x in cmd] if isinstance(cmd, (list, tuple)) else [str(cmd)])
                return real_run(cmd, *args, **kwargs)

            with mock.patch("dots_drift.subprocess.run", side_effect=_spy):
                rep_ok = dots_drift.sync_layers(env=env)
            self.assertTrue(rep_ok["synced"])
            for c in calls:
                self.assertNotIn("sudo", c)

    def test_dots_bash_cli_json_apply_update_and_quiet_flags(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            ws = _create_isolated_repo(root)
            bare_origin = root / "origin.git"
            _git(root, "clone", "--bare", str(ws["repo_root"]), str(bare_origin))
            _git(ws["repo_root"], "remote", "add", "origin", str(bare_origin))
            _git(ws["repo_root"], "fetch", "origin")
            _git(ws["repo_root"], "branch", "--set-upstream-to=origin/main", "main")

            env = _env_for(ws, DOTS_PROFILE="minimal")

            # 1. dots status --json -> pure JSON stdout, 0 stderr
            p_st = subprocess.run(
                [str(ws["dots_bin"]), "status", "--json"],
                env=env,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(p_st.returncode, 0, p_st.stderr)
            self.assertEqual(p_st.stderr, "")
            st_json = json.loads(p_st.stdout)
            self.assertEqual(st_json["tool"], "dots")
            self.assertEqual(st_json["profile"], "minimal")
            self.assertEqual(st_json["status"], "drift")

            # 2. dots doctor --json on drift -> rc=2, valid JSON
            p_doc = subprocess.run(
                [str(ws["dots_bin"]), "doctor", "--json"],
                env=env,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(p_doc.returncode, 2)
            self.assertEqual(json.loads(p_doc.stdout)["status"], "drift")

            # 3. dots status with DOTS_QUIET_DRIFT=1 suppresses stderr warning; block exits 2
            p_quiet = subprocess.run(
                [str(ws["dots_bin"]), "status"],
                env={**env, "DOTS_QUIET_DRIFT": "1"},
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(p_quiet.returncode, 0)
            self.assertEqual(p_quiet.stderr, "")

            p_blk = subprocess.run(
                [str(ws["dots_bin"]), "--drift-policy", "block", "status"],
                env=env,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(p_blk.returncode, 2)
            self.assertIn("[dots drift]", p_blk.stderr)

            # 4. dots apply installs files and automatically stamps -> status --json becomes ok
            p_app = subprocess.run(
                [str(ws["dots_bin"]), "apply"],
                env=env,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(p_app.returncode, 0, p_app.stdout + p_app.stderr)
            p_ok = subprocess.run(
                [str(ws["dots_bin"]), "status", "--json"],
                env=env,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(p_ok.returncode, 0)
            self.assertEqual(json.loads(p_ok.stdout)["status"], "ok")

            # 5. Simulate upstream commit and verify dots update pulls, applies, and stamps
            pusher = root / "pusher"
            _git(root, "clone", str(bare_origin), str(pusher))
            _git(pusher, "config", "user.name", "Pusher")
            _git(pusher, "config", "user.email", "pusher@example.com")
            (pusher / "configs" / "zsh" / ".zshrc").write_text("export ZSH_OK=99\n", encoding="utf-8")
            _git(pusher, "add", "configs/zsh/.zshrc")
            _git(pusher, "commit", "-m", "upstream zshrc")
            _git(pusher, "push", "origin", "main")

            p_upd = subprocess.run(
                [str(ws["dots_bin"]), "update"],
                env=env,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(p_upd.returncode, 0, p_upd.stdout + p_upd.stderr)
            self.assertEqual((ws["home_dir"] / ".zshrc").read_text(encoding="utf-8"), "export ZSH_OK=99\n")

            p_after = subprocess.run(
                [str(ws["dots_bin"]), "doctor", "--json"],
                env=env,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(p_after.returncode, 0)
            self.assertEqual(json.loads(p_after.stdout)["status"], "ok")

            # 6. dots apply --quiet-drift & dots update --quiet-drift work; DOTS_CONFIG_FILE is respected; symlink refused
            alt_cfg = root / "alt_dots_config"
            alt_cfg.write_text("PROFILE=server\n", encoding="utf-8")
            alt_env = {**env, "DOTS_CONFIG_FILE": str(alt_cfg)}
            alt_env.pop("DOTS_PROFILE", None)
            p_prof_get = subprocess.run(
                [str(ws["dots_bin"]), "profile", "get"],
                env=alt_env,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(p_prof_get.returncode, 0)
            self.assertEqual(p_prof_get.stdout.strip(), "server")

            p_app_q = subprocess.run(
                [str(ws["dots_bin"]), "apply", "--dry-run", "--quiet-drift"],
                env=alt_env,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(p_app_q.returncode, 0, p_app_q.stdout + p_app_q.stderr)
            self.assertNotIn("--quiet-drift", p_app_q.stdout)

            p_upd_q = subprocess.run(
                [str(ws["dots_bin"]), "update", "--dry-run", "--quiet-drift"],
                env=alt_env,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(p_upd_q.returncode, 0, p_upd_q.stdout + p_upd_q.stderr)

            outside_sym = root / "outside_dot.txt"
            outside_sym.write_text("KEEP_DOT\n", encoding="utf-8")
            (ws["home_dir"] / ".zshrc").unlink()
            (ws["home_dir"] / ".zshrc").symlink_to(outside_sym)
            p_sym_apply = subprocess.run(
                [str(ws["dots_bin"]), "apply"],
                env=env,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertNotEqual(p_sym_apply.returncode, 0)
            self.assertEqual(outside_sym.read_text(encoding="utf-8"), "KEEP_DOT\n")


if __name__ == "__main__":
    unittest.main()
