import os
import shutil
import tempfile
import unittest

from scrty import Limits, Sandbox


class Base(unittest.TestCase):
    """Gives every test a throwaway home folder, a host folder, and sandbox helpers."""

    def setUp(self):
        self.home = tempfile.mkdtemp(prefix="scrty-test-")
        self.addCleanup(shutil.rmtree, self.home, True)
        self.boxes = os.path.join(self.home, "boxes")
        self.host = os.path.join(self.home, "host")
        os.mkdir(self.host)
        self._n = 0

    def box(self, grants=("fs.read", "fs.write"), **limits):
        self._n += 1
        return Sandbox.create(self.boxes, f"t{self._n}", Limits(**{"timeout_s": 10, **limits}), grants)

    def run_src(self, src, box=None, **limits):
        box = box or self.box(**limits)
        return box.run(src)

    def out(self, src, **limits):
        res = self.run_src(src, **limits)
        self.assertTrue(res["ok"], res["error"])
        return res["output"]

    def code(self, src, **limits):
        res = self.run_src(src, **limits)
        self.assertFalse(res["ok"], f"expected an error, got output {res['output']!r}")
        return res["error"]["code"]

    def host_file(self, name, data):
        path = os.path.join(self.host, name)
        with open(path, "wb") as f:
            f.write(data)
        return path
