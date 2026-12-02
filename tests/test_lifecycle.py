import contextlib
import io
import json
import os
import sys
import threading
import time

from scrty import ScrtyError, Sandbox
from scrty import winjob
from scrty.cli import main

from .helpers import Base


class LifecycleTests(Base):
    def test_info_reports_limits_and_usage(self):
        box = self.box(disk_bytes=1024 * 1024)
        box.run('tool("fs.write", {"path": "a.txt", "content": "hello"});')
        info = box.info()
        self.assertEqual(info["limits"]["disk_bytes"], 1024 * 1024)
        self.assertEqual(info["usage"]["runs"], 1)
        self.assertGreater(info["usage"]["disk_used"], 5)
        self.assertFalse(info["running"])
        self.assertEqual(info["grants"], ["fs.read", "fs.write"])

    def test_duplicate_and_missing_sandboxes(self):
        box = self.box()
        with self.assertRaises(ScrtyError) as cm:
            Sandbox.create(self.boxes, box.name)
        self.assertEqual(cm.exception.code, "E_SANDBOX")
        with self.assertRaises(ScrtyError) as cm:
            Sandbox(self.boxes, "nothere").run("print(1);")
        self.assertEqual(cm.exception.code, "E_SANDBOX")
        with self.assertRaises(ScrtyError) as cm:
            Sandbox(self.boxes, "nothere").delete()
        self.assertEqual(cm.exception.code, "E_SANDBOX")

    def test_delete_removes_everything(self):
        box = self.box()
        box.run('tool("fs.write", {"path": "a.txt", "content": "x"});')
        box.delete()
        self.assertEqual(os.listdir(self.boxes), [])
        with self.assertRaises(ScrtyError):
            box.info()
        Sandbox.create(self.boxes, box.name)  # the name is free again

    def test_delete_with_wipe(self):
        box = self.box()
        box.run('tool("fs.write", {"path": "a.txt", "content": "secret"});')
        box.delete(wipe=True)
        self.assertEqual(os.listdir(self.boxes), [])

    def test_delete_large_sandbox_is_one_file_removal(self):
        box = self.box(disk_bytes=64 * 1024 * 1024)
        box.import_path(self.host_file("big.bin", b"q" * (4 * 1024 * 1024)), "big.bin")
        started = time.monotonic()
        box.delete()
        self.assertLess(time.monotonic() - started, 5)
        self.assertEqual(os.listdir(self.boxes), [])

    def test_delete_while_running_stops_then_removes(self):
        box = self.box(cpu_steps=10**13, timeout_s=60)
        result = {}
        worker = threading.Thread(target=lambda: result.update(box.run("while true { }")))
        worker.start()
        deadline = time.time() + 10
        while not os.path.exists(box.lock_path) and time.time() < deadline:
            time.sleep(0.01)
        self.assertTrue(os.path.exists(box.lock_path), "the run never started")
        box.delete()
        worker.join(15)
        self.assertFalse(worker.is_alive())
        self.assertEqual(result["error"]["code"], "E_STOPPED")
        self.assertEqual(os.listdir(self.boxes), [])  # container, lock and stop file are all gone

    def test_busy_sandbox_refuses_second_operation(self):
        box = self.box()
        with open(box.lock_path, "w") as f:
            f.write("{}")
        with self.assertRaises(ScrtyError) as cm:
            box.run("print(1);")
        self.assertEqual(cm.exception.code, "E_SANDBOX")

    def test_stale_lock_is_ignored(self):
        box = self.box()
        with open(box.lock_path, "w") as f:
            f.write("{}")
        old = time.time() - 100
        os.utime(box.lock_path, (old, old))
        self.assertEqual(box.run("print(1);")["output"], "1\n")

    def test_job_object_is_optional_and_windows_only(self):
        if sys.platform == "win32":
            self.assertTrue(winjob.available())
            self.skipTest("not applying a Job Object to the test process itself")
        self.assertFalse(winjob.available())
        with self.assertRaises(ScrtyError):
            winjob.apply_memory_limit(1 << 30)


class CliTests(Base):
    def cli(self, *argv):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = main(["--home", self.boxes, *argv])
        return code, out.getvalue(), err.getvalue()

    def test_full_cli_flow(self):
        code, out, _ = self.cli("new", "demo", "--mem", "8MB", "--disk", "1MB", "--cpu-steps", "100000",
                                "--timeout", "5s", "--grant", "fs.read,fs.write")
        self.assertEqual(code, 0, out)

        ok_script = self.host_file("ok.scrty", b'tool("fs.write", {"path": "o.txt", "content": "hi"}); print("hi");')
        code, out, _ = self.cli("run", "demo", ok_script, "--json")
        result = json.loads(out)
        self.assertEqual((code, result["ok"], result["output"]), (0, True, "hi\n"))

        bad_script = self.host_file("bad.scrty", b"print(nope);")
        code, out, _ = self.cli("run", "demo", bad_script, "--json")
        self.assertEqual(code, 1)
        self.assertEqual(json.loads(out)["error"]["code"], "E_NAME")
        code, _, err = self.cli("run", "demo", bad_script)
        self.assertEqual(code, 1)
        self.assertIn("E_NAME", err)

        target = os.path.join(self.host, "o.txt")
        self.assertEqual(self.cli("export", "demo", "o.txt", target)[0], 0)
        with open(target) as f:
            self.assertEqual(f.read(), "hi")
        self.assertEqual(self.cli("import", "demo", self.host_file("in.txt", b"x"), "in.txt")[0], 0)

        code, out, _ = self.cli("info", "demo")
        self.assertEqual(code, 0)
        self.assertIn("demo", out)
        self.assertIn("fs.write", out)
        self.assertIn("100000", out)

        self.assertEqual(self.cli("delete", "demo", "--force")[0], 0)
        code, _, err = self.cli("info", "demo")
        self.assertEqual(code, 2)
        self.assertIn("E_SANDBOX", err)

    def test_cli_rejects_bad_limits(self):
        code, _, err = self.cli("new", "x1", "--mem", "lots")
        self.assertEqual(code, 2)
        self.assertIn("E_CONFIG", err)
