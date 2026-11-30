"""Exercise the installer in a disposable container directory."""

import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]


class InstallTests(unittest.TestCase):
    def test_first_run_and_service_install(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            checkout = root / "Klipper-Zoom"
            checkout.mkdir()
            for name in ("install.sh", "ptz_server.py", "config.example.json", "requirements.txt"):
                shutil.copy2(ROOT / name, checkout / name)
            subprocess.run(["git", "init", "-q", "-b", "main", str(checkout)], check=True)
            subprocess.run(["git", "-C", str(checkout), "remote", "add", "origin", "git@github.com:example/Klipper-Zoom.git"], check=True)

            fake_bin = root / "bin"
            fake_bin.mkdir()
            sudo = fake_bin / "sudo"
            sudo.write_text("""#!/usr/bin/env python3
import os, pathlib, shutil, sys
args = sys.argv[1:]
target = pathlib.Path(os.environ['TEST_INSTALL_DIR'])
if args[0] == 'install':
    shutil.copy2(args[-2], target / pathlib.Path(args[-1]).name)
elif args[0] == 'systemctl':
    with (target / 'systemctl.log').open('a') as log:
        log.write(' '.join(args[1:]) + '\\n')
else:
    raise SystemExit(f'unexpected sudo command: {args}')
""")
            sudo.chmod(0o755)
            env = os.environ.copy()
            env["PATH"] = f"{fake_bin}:{env['PATH']}"
            env["TEST_INSTALL_DIR"] = str(root)

            first = subprocess.run(["bash", "install.sh"], cwd=checkout, env=env, capture_output=True, text=True, check=True)
            self.assertIn("Created", first.stdout)
            self.assertTrue((checkout / "config.local.json").is_file())
            self.assertFalse((root / "digital-ptz.service").exists())

            second = subprocess.run(["bash", "install.sh"], cwd=checkout, env=env, capture_output=True, text=True, check=True)
            self.assertIn("moonraker-update.conf", second.stdout)
            subprocess.run([str(checkout / ".venv/bin/python"), "-c", "from PIL import Image; import ptz_server"], cwd=checkout, check=True)
            unit = (root / "digital-ptz.service").read_text()
            self.assertIn(f"WorkingDirectory={checkout}", unit)
            self.assertIn(f'--config "{checkout}/config.local.json"', unit)
            self.assertIn("CPUQuota=100%", unit)
            self.assertIn("Nice=10", unit)
            self.assertIn("daemon-reload", (root / "systemctl.log").read_text())
            self.assertIn("enable --now digital-ptz.service", (root / "systemctl.log").read_text())
            update = (checkout / "moonraker-update.conf").read_text()
            self.assertIn("origin: git@github.com:example/Klipper-Zoom.git", update)
            self.assertIn(f"path: {checkout}", update)
            self.assertIn("managed_services: digital-ptz", update)


if __name__ == "__main__":
    unittest.main()
