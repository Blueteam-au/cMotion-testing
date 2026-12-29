import json
from pathlib import Path
import subprocess
import tempfile
import unittest

import linux_runtime


class LinuxRuntimeTests(unittest.TestCase):
    def test_default_only_stages_standard_runtime(self):
        with tempfile.TemporaryDirectory() as tmp:
            dest = Path(tmp, "out")
            linux_runtime.render(dest)
            self.assertEqual(list(dest.iterdir()), [dest / "daemon.json"])
            self.assertEqual(json.loads((dest / "daemon.json").read_text()), {
                "experimental": True,
                "runtimes": {"c4-restore": {"runtimeType": "io.containerd.runc.v2", "options": {
                    "Root": "/run/docker/runtime-runc", "SystemdCgroup": True,
                    "CriuImagePath": "/run/c4-migrate/slot/fin"}}}})
            with self.assertRaises(FileExistsError):
                linux_runtime.render(dest, 5, True)

    def test_each_runtime_only_acknowledges_its_own_restore(self):
        with tempfile.TemporaryDirectory() as tmp:
            dest = Path(tmp, "out")
            linux_runtime.render(dest, 5, True)
            runtimes = json.loads((dest / "daemon.json").read_text())["runtimes"]
            self.assertEqual(len(runtimes), 6)
            for suffix in ("", "-0", "-1", "-2", "-3", "-4"):
                options = runtimes["c4-restore" + suffix]["options"]
                slot = "/run/c4-migrate/slot" + suffix
                self.assertEqual(options["CriuImagePath"], slot + "/fin")
                self.assertEqual(options["CriuWorkPath"], slot + "/work")
                script = (dest / Path(options["BinaryName"]).name).read_text()
                self.assertIn(slot + "/work/paging", script)

            work = dest / "slot-1/work"
            work.mkdir(parents=True)
            marker = work / "runtime"
            (work / "paging").touch()

            def run(suffix, action):
                script = (dest / ("cmotion-runc" + suffix)).read_text()
                script = script.replace("/run/c4-migrate", str(dest)).replace(
                    "exec runc", "printf '%s\\n'")
                return subprocess.check_output(["bash", "-c", script, "runc", action, "a b"],
                                               text=True).splitlines()

            self.assertEqual(run("-0", "restore"), ["restore", "a b"])
            self.assertEqual(run("-1", "create"), ["create", "a b"])
            self.assertFalse(marker.exists())
            self.assertEqual(run("-1", "restore"), ["restore", "--lazy-pages", "a b"])
            self.assertTrue(marker.exists())
