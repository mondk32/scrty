import json
import os
import sqlite3

from scrty import ScrtyError, Sandbox, Tool
from scrty.vfs import normalize

from .helpers import Base


def fs_call(tool_name, **args):
    return f"tool({json.dumps(tool_name)}, {json.dumps(args)});"


class PathTests(Base):
    BAD = [
        "../x", "a/../../b", "..", "/etc/passwd", "C:/x", "c:\\x", "\\\\server\\share\\x", "a\\b",
        "con", "NUL.txt", "aux", "com1", "LPT9.log", "a/./b", "a//b", "a/", "x:stream", "name.", "a b",
        "\x00", "caf\u00e9", "a" * 100, "/".join(["d"] * 20),
    ]

    def test_normalize_rejects_bad_paths(self):
        for p in self.BAD:
            with self.assertRaises(ScrtyError, msg=repr(p)) as cm:
                normalize(p)
            self.assertEqual(cm.exception.code, "E_PATH", repr(p))

    def test_normalize_accepts_good_paths(self):
        self.assertEqual(normalize("a/b.txt"), "a/b.txt")
        self.assertEqual(normalize("A/B.TXT"), "a/b.txt")
        self.assertEqual(normalize(""), "")
        self.assertEqual(normalize("."), "")

    def test_script_cannot_escape_the_sandbox(self):
        for p in ["../secret.txt", "/etc/passwd", "C:/Windows/win.ini", "a/../../b", "..\\..\\x"]:
            for tool in ("fs.read", "fs.exists", "fs.list", "fs.remove"):
                self.assertEqual(self.code(fs_call(tool, path=p)), "E_PATH", (tool, p))
            self.assertEqual(self.code(fs_call("fs.write", path=p, content="x")), "E_PATH", p)

    def test_sandbox_names_are_validated(self):
        for name in ["..", "a/b", "a\\b", "con", "", "x" * 40, "UPPER", "a.b", "C:"]:
            with self.assertRaises(ScrtyError, msg=repr(name)):
                Sandbox(self.boxes, name)


class PythonInternalsTests(Base):
    def test_dangerous_names_do_not_exist(self):
        for name in ["open", "eval", "exec", "import", "__import__", "os", "sys", "globals", "getattr",
                     "compile", "input", "exit", "vars", "dir", "__builtins__", "subprocess"]:
            self.assertEqual(self.code(f"print({name});"), "E_NAME", name)

    def test_attribute_syntax_does_not_exist(self):
        for src in ['print("".__class__);', "print(print.__globals__);", "let x = [].append;"]:
            self.assertEqual(self.code(src), "E_SYNTAX", src)

    def test_magic_keys_are_just_keys(self):
        self.assertEqual(self.code('let m = {}; print(m["__class__"]);'), "E_KEY")

    def test_builtins_are_opaque_and_protected(self):
        self.assertEqual(self.out("print(print);"), "<builtin print>\n")
        self.assertEqual(self.code("print = 1;"), "E_NAME")

    def test_tool_results_cannot_carry_python_objects(self):
        leak = Tool("x.leak", {}, "x.leak", lambda ctx, a: object())
        box = self.box(grants=("x.leak",))
        self.assertEqual(box.run('tool("x.leak", {});', extra_tools=[leak])["error"]["code"], "E_TOOL")
        badmap = Tool("x.badmap", {}, "x.badmap", lambda ctx, a: {1: 2})
        box = self.box(grants=("x.badmap",))
        self.assertEqual(box.run('tool("x.badmap", {});', extra_tools=[badmap])["error"]["code"], "E_TOOL")

    def test_tool_exceptions_do_not_leak_details(self):
        def boom(ctx, a):
            raise ValueError("secret-host-detail")

        box = self.box(grants=("x.boom",))
        res = box.run('tool("x.boom", {});', extra_tools=[Tool("x.boom", {}, "x.boom", boom)])
        self.assertEqual(res["error"]["code"], "E_TOOL")
        self.assertNotIn("secret", json.dumps(res))


class CapabilityTests(Base):
    def test_denied_without_grant_and_audited(self):
        box = self.box(grants=())
        res = box.run(fs_call("fs.write", path="a.txt", content="x"))
        self.assertEqual(res["error"]["code"], "E_DENIED")
        self.assertIn("capability.denied", [e["event"] for e in box.audit_log()])

    def test_read_grant_does_not_allow_write(self):
        box = self.box(grants=("fs.read",))
        self.assertEqual(box.run(fs_call("fs.write", path="a.txt", content="x"))["error"]["code"], "E_DENIED")
        self.assertEqual(box.run(fs_call("fs.read", path="missing.txt"))["error"]["code"], "E_NOTFOUND")

    def test_unknown_tool_and_bad_arguments(self):
        self.assertEqual(self.code('tool("net.fetch", {"url": "http://example.com"});'), "E_TOOL")
        self.assertEqual(self.code('tool("fs.read", {});'), "E_TOOL")
        self.assertEqual(self.code('tool("fs.read", {"path": 1});'), "E_TOOL")
        self.assertEqual(self.code('tool("fs.read", {"path": "a", "extra": 1});'), "E_TOOL")
        self.assertEqual(self.code('tool("fs.read", 5);'), "E_TYPE")

    def test_host_registered_tool_needs_grant(self):
        echo = Tool("custom.echo", {"text": "string"}, "custom.echo", lambda ctx, a: a["text"].upper())
        src = 'print(tool("custom.echo", {"text": "hi"}));'
        self.assertEqual(self.box(grants=("custom.echo",)).run(src, extra_tools=[echo])["output"], "HI\n")
        self.assertEqual(self.box(grants=()).run(src, extra_tools=[echo])["error"]["code"], "E_DENIED")

    def test_filesystem_tools_roundtrip(self):
        src = """
        tool("fs.write", {"path": "dir/a.txt", "content": "hello"});
        tool("fs.append", {"path": "dir/a.txt", "content": " world"});
        print(tool("fs.read", {"path": "dir/a.txt"}));
        print(tool("fs.list", {"path": "dir"}), tool("fs.list", {"path": "."}));
        print(tool("fs.exists", {"path": "DIR/A.TXT"}), tool("fs.exists", {"path": "nope"}));
        tool("fs.remove", {"path": "dir"});
        print(tool("fs.list", {"path": "."}));
        """
        self.assertEqual(self.out(src), 'hello world\n["a.txt"] ["dir/"]\ntrue false\n[]\n')

    def test_state_persists_between_runs(self):
        box = self.box()
        box.run(fs_call("fs.write", path="keep.txt", content="data"))
        self.assertEqual(box.run('print(tool("fs.read", {"path": "keep.txt"}));')["output"], "data\n")


class LimitTests(Base):
    def test_infinite_loop_hits_step_limit(self):
        self.assertEqual(self.code("while true { }", cpu_steps=100_000), "E_STEPS")

    def test_infinite_loop_hits_time_limit(self):
        res = self.run_src("while true { }", cpu_steps=10**12, timeout_s=0.5)
        self.assertEqual(res["error"]["code"], "E_TIME")
        self.assertLess(res["elapsed_ms"], 5000)

    def test_deep_recursion(self):
        src = "fn f(n) { return f(n + 1); } f(0);"
        self.assertEqual(self.code(src), "E_DEPTH")
        self.assertEqual(self.code(src, max_depth=1000), "E_DEPTH")

    def test_deeply_nested_source_does_not_crash(self):
        self.assertEqual(self.code("print(" + "(" * 5000 + "1" + ")" * 5000 + ");"), "E_SYNTAX")
        self.assertEqual(self.code("let x = " + "[" * 5000 + "]" * 5000 + ";"), "E_SYNTAX")
        self.assertEqual(self.code("print(" + "-" * 5000 + "1);"), "E_SYNTAX")
        self.assertEqual(self.code("print(" + "+".join(["1"] * 20000) + ");"), "E_DEPTH")

    def test_huge_string_growth(self):
        self.assertIn(self.code('let s = "x"; while true { s = s + s; }'), ("E_LIMIT", "E_MEMORY"))

    def test_huge_list_growth(self):
        self.assertIn(self.code("let l = [1]; while true { l = l + l; }"), ("E_LIMIT", "E_MEMORY"))

    def test_huge_range(self):
        self.assertEqual(self.code("let r = range(1000000000);"), "E_LIMIT")

    def test_collection_limit(self):
        self.assertEqual(self.code("let l = []; while true { push(l, 1); }", max_collection=10), "E_LIMIT")

    def test_memory_budget_is_enforced_and_uncatchable(self):
        src = "let i = 0; while true { let s = str(i); i = i + 1; }"
        self.assertEqual(self.code(src, mem_bytes=1024 * 1024), "E_MEMORY")
        self.assertEqual(self.code("try { " + src + " } catch e { print(1); }", mem_bytes=1024 * 1024), "E_MEMORY")

    def test_output_limit(self):
        self.assertEqual(self.code('while true { print("xxxxxxxxxx"); }'), "E_LIMIT")

    def test_self_referential_values(self):
        self.assertEqual(self.code("let l = []; push(l, l); print(l);"), "E_LIMIT")
        self.assertEqual(self.code("let a = []; push(a, a); let b = []; push(b, b); print(a == b);"), "E_LIMIT")


class StorageTests(Base):
    BIG = 'let s = "x"; for i in range(13) { s = s + s; } '  # 8192 characters

    def test_write_past_quota_fails_cleanly(self):
        box = self.box(disk_bytes=4096)
        res = box.run(self.BIG + 'tool("fs.write", {"path": "big.txt", "content": s});')
        self.assertEqual(res["error"]["code"], "E_STORAGE")
        self.assertEqual(box.run('print(tool("fs.exists", {"path": "big.txt"}));')["output"], "false\n")
        self.assertLessEqual(box.info()["usage"]["disk_used"], 4096)

    def test_many_small_files_hit_the_quota(self):
        box = self.box(disk_bytes=4096)
        src = 'let i = 0; while true { tool("fs.write", {"path": "f" + str(i) + ".txt", "content": "0123456789"}); i = i + 1; }'
        self.assertEqual(box.run(src)["error"]["code"], "E_STORAGE")
        self.assertLessEqual(box.info()["usage"]["disk_used"], 4096)

    def test_storage_error_is_catchable(self):
        src = self.BIG + 'try { tool("fs.write", {"path": "big.txt", "content": s}); } catch e { print(e["code"]); }'
        self.assertEqual(self.out(src, disk_bytes=4096), "E_STORAGE\n")

    def test_remove_frees_space(self):
        box = self.box(disk_bytes=1024 * 1024)
        box.run('tool("fs.write", {"path": "d/a.txt", "content": "hello"});')
        self.assertGreater(box.info()["usage"]["disk_used"], 0)
        box.run('tool("fs.remove", {"path": "d"});')
        self.assertEqual(box.info()["usage"]["disk_used"], 0)


class TransferTests(Base):
    def make_tree(self):
        tree = os.path.join(self.host, "tree")
        os.makedirs(os.path.join(tree, "sub"))
        for rel, data in (("a.txt", b"hello"), ("sub/b.bin", bytes(range(256)))):
            with open(os.path.join(tree, *rel.split("/")), "wb") as f:
                f.write(data)
        return tree

    def test_import_export_roundtrip(self):
        box = self.box()
        summary = box.import_path(self.make_tree(), "data")
        self.assertEqual((summary["files"], summary["bytes"]), (2, 261))
        self.assertEqual(box.run('print(tool("fs.list", {"path": "data"}));')["output"], '["a.txt", "sub/"]\n')
        out = os.path.join(self.host, "out")
        box.export_path("data", out)
        with open(os.path.join(out, "a.txt"), "rb") as f:
            self.assertEqual(f.read(), b"hello")
        with open(os.path.join(out, "sub", "b.bin"), "rb") as f:
            self.assertEqual(f.read(), bytes(range(256)))

    def test_export_never_overwrites(self):
        box = self.box()
        box.import_path(self.host_file("a.txt", b"1"), "a.txt")
        target = os.path.join(self.host, "copy.txt")
        box.export_path("a.txt", target)
        with self.assertRaises(ScrtyError) as cm:
            box.export_path("a.txt", target)
        self.assertEqual(cm.exception.code, "E_EXPORT")

    def test_export_rejects_bad_sandbox_paths(self):
        box = self.box()
        for p in ("../x", "/etc/passwd", "C:/x"):
            with self.assertRaises(ScrtyError) as cm:
                box.export_path(p, os.path.join(self.host, "o"))
            self.assertEqual(cm.exception.code, "E_PATH")
        with self.assertRaises(ScrtyError) as cm:
            box.export_path("nope", os.path.join(self.host, "o"))
        self.assertEqual(cm.exception.code, "E_NOTFOUND")

    def test_import_rejects_invalid_names(self):
        box = self.box()
        path = self.host_file("My File.txt", b"x")
        with self.assertRaises(ScrtyError) as cm:
            box.import_path(path)
        self.assertEqual(cm.exception.code, "E_PATH")
        with self.assertRaises(ScrtyError) as cm:
            box.import_path(path, "con.txt")
        self.assertEqual(cm.exception.code, "E_PATH")
        box.import_path(path, "my_file.txt")

    def test_import_over_quota_is_refused_and_leaves_nothing(self):
        box = self.box(disk_bytes=4096)
        with self.assertRaises(ScrtyError) as cm:
            box.import_path(self.host_file("big.bin", b"z" * 10000), "big.bin")
        self.assertEqual(cm.exception.code, "E_STORAGE")
        self.assertEqual(box.info()["usage"]["disk_used"], 0)

    def test_import_rejects_symlinks(self):
        target = self.host_file("t.txt", b"x")
        link = os.path.join(self.host, "lnk")
        try:
            os.symlink(target, link)
        except (OSError, NotImplementedError, AttributeError):
            self.skipTest("symlinks are not available on this system")
        box = self.box()
        with self.assertRaises(ScrtyError) as cm:
            box.import_path(link, "x")
        self.assertEqual(cm.exception.code, "E_IMPORT")
        folder = os.path.join(self.host, "d")
        os.mkdir(folder)
        os.symlink(target, os.path.join(folder, "inner"))
        with self.assertRaises(ScrtyError) as cm:
            box.import_path(folder, "d")
        self.assertEqual(cm.exception.code, "E_IMPORT")

    def test_transfers_and_errors_are_audited(self):
        box = self.box()
        box.import_path(self.host_file("a.txt", b"1"), "a.txt")
        box.export_path("a.txt", os.path.join(self.host, "o.txt"))
        with self.assertRaises(ScrtyError):
            box.export_path("a.txt", os.path.join(self.host, "o.txt"))
        events = [e["event"] for e in box.audit_log()]
        for name in ("import", "export", "error"):
            self.assertIn(name, events)

    def test_audit_log_is_append_only(self):
        box = self.box()
        box.run(fs_call("fs.write", path="a.txt", content="x"))
        self.assertGreater(len(box.audit_log()), 0)
        db = sqlite3.connect(box.box)
        try:
            with self.assertRaises(sqlite3.Error):
                db.execute("DELETE FROM audit")
            with self.assertRaises(sqlite3.Error):
                db.execute("UPDATE audit SET event = 'x'")
        finally:
            db.close()
