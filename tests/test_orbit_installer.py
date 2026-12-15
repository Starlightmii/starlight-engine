"""Offline, isolated end-to-end tests for the Orbit entry point."""
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
REAL_PYTHON = shutil.which("python3.11")
GITHUB = "https://github.com/Starlightmii/starlight-engine.git"


@unittest.skipUnless(REAL_PYTHON and shutil.which("git") and os.getuid(),
                     "run as a regular user with Python 3.11 and git")
class TestOrbit(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="orbit-check-")
        self.addCleanup(self.temp.cleanup)
        self.base = Path(self.temp.name)
        self.home = self.base / "fake home"
        self.home.mkdir()
        self.repo = self.base / "project fixture"
        self.repo.mkdir()
        self.env = {
            "PATH": os.environ["PATH"],
            "HOME": str(self.home),
            "XDG_CONFIG_HOME": str(self.home / "config"),
            "XDG_DATA_HOME": str(self.home / "data"),
            "STARLIGHT_BIN_DIR": str(self.home / "bin"),
            "GIT_CONFIG_NOSYSTEM": "1",
            "NO_COLOR": "1",
        }
        for rel in ("install.sh", "scripts/install-launcher.sh", "bin/starlight"):
            target = self.repo / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(ROOT / rel, target)
        (self.repo / "engines/voice/tui4").mkdir(parents=True)
        (self.repo / "engines/voice/tui4/app.py").touch()
        (self.repo / "config").mkdir()
        (self.repo / "config/voice-runtime.txt").write_text("# fixture\n")
        # Fixture implements only the entry point contract, never launches a service.
        (self.repo / "main.py").write_text("import sys\nassert sys.argv[1:]==['ui','--help']\nprint('fixture UI help')\n")
        self.git("init", "-q", "-b", "main")
        self.git("add", "--all")
        self.git("-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid",
                 "commit", "-qm", "Orbit fixture")
        self.git("config", "--global", f"url.{self.repo.as_uri()}.insteadOf", GITHUB)
        # Actual launcher requires Textual. Add a fixture module only for these tests.
        self.modules = self.base / "modules"
        self.modules.mkdir()
        (self.modules / "textual.py").touch()
        self.env["PYTHONPATH"] = str(self.modules)

    def git(self, *args):
        return subprocess.run(["git", *args], cwd=self.repo, env=self.env, check=True, capture_output=True)

    def shell(self, *args, script=None):
        return subprocess.run(["bash", str(script or self.repo / "install.sh"), *args],
                              cwd=self.base, env=self.env, text=True, capture_output=True, timeout=30)

    def test_check_never_creates_installation(self):
        result = self.shell("--check", "--python", REAL_PYTHON)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("No files or services changed", result.stdout)
        self.assertNotIn("\x1b", result.stdout)
        self.assertFalse((self.home / "config").exists())
        self.assertFalse((self.home / "bin").exists())

    def test_install_rerun_and_launcher(self):
        for _ in range(2):
            result = self.shell("--yes", "--python", REAL_PYTHON)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn("TERMINAL APP READY", result.stdout)
        launcher = self.home / "bin/starlight"
        self.assertEqual(launcher.resolve(), self.repo / "bin/starlight")
        ret = subprocess.run([str(launcher), "ui", "--help"],
                             env=self.env, text=True, capture_output=True, check=True, timeout=10)
        self.assertIn("fixture UI help", ret.stdout)

    def test_conflicting_launcher_cannot_change_registration(self):
        cfg = self.home / "config/starlight/installation.json"
        cfg.parent.mkdir(parents=True)
        cfg.write_text("existing config\n")
        launcher = self.home / "bin/starlight"
        launcher.parent.mkdir()
        launcher.write_text("not ours\n")
        result = self.shell("--yes", "--python", REAL_PYTHON)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("Existing unrelated launcher", result.stderr)
        self.assertEqual(cfg.read_text(), "existing config\n")
        self.assertEqual(launcher.read_text(), "not ours\n")

    def test_downloaded_entry_clones_and_reuses(self):
        bootstrap = self.base / "downloaded.sh"
        shutil.copy2(self.repo / "install.sh", bootstrap)
        install_to = self.home / "cloned project"
        for _ in range(2):
            result = self.shell("--yes", "--path", str(install_to), "--python", REAL_PYTHON, script=bootstrap)
            self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue((install_to / ".git").is_dir())
        self.assertEqual((self.home / "bin/starlight").resolve(), install_to / "bin/starlight")
        self.assertIn("existing checkout unchanged", result.stdout)

    def test_downloaded_check_no_clone(self):
        bootstrap = self.base / "downloaded.sh"
        shutil.copy2(self.repo / "install.sh", bootstrap)
        install_to = self.home / "never created"
        result = self.shell("--check", "--path", str(install_to), "--python", REAL_PYTHON, script=bootstrap)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse(install_to.exists())


if __name__ == "__main__":
    unittest.main()

