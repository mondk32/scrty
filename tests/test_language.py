import json

from .helpers import Base


class LanguageTests(Base):
    def test_arithmetic_and_precedence(self):
        self.assertEqual(self.out("print(1 + 2 * 3, (1 + 2) * 3);"), "7 9\n")

    def test_floor_division_and_modulo(self):
        self.assertEqual(self.out("print(7 / 2, -7 / 2, -7 % 3);"), "3 -4 2\n")

    def test_floats(self):
        self.assertEqual(self.out("print(1.5 + 2.25, 7.0 / 2.0);"), "3.75 3.5\n")

    def test_strings_and_escapes(self):
        self.assertEqual(self.out('print("a" + "b", len("h\u00e9llo"));'), "ab 5\n")
        self.assertEqual(self.out(r'print("a\tb");'), "a\tb\n")

    def test_lists_and_maps(self):
        src = 'let xs = [1, 2]; push(xs, 3); let m = {"a": 1}; m["b"] = 2; print(xs, m, len(xs), keys(m));'
        self.assertEqual(self.out(src), '[1, 2, 3] {"a": 1, "b": 2} 3 ["a", "b"]\n')

    def test_for_over_list_and_map(self):
        self.assertEqual(self.out('let m = {"x": 1, "y": 2}; for k in m { print(k); }'), "x\ny\n")
        self.assertEqual(self.out("for i in range(3) { print(i); }"), "0\n1\n2\n")

    def test_loops_break_continue(self):
        src = """
        let total = 0;
        for i in range(10) {
            if i % 2 == 0 { continue; }
            if i > 7 { break; }
            total = total + i;
        }
        let n = 0;
        while true { n = n + 1; if n == 5 { break; } }
        print(total, n);
        """
        self.assertEqual(self.out(src), "16 5\n")

    def test_functions_recursion_closures(self):
        src = """
        fn fib(n) { if n < 2 { return n; } return fib(n - 1) + fib(n - 2); }
        fn make() { let n = 0; fn inc() { n = n + 1; return n; } return inc; }
        let c = make();
        c();
        print(fib(15), c());
        """
        self.assertEqual(self.out(src), "610 2\n")

    def test_if_else_chain(self):
        src = 'fn f(x) { if x < 0 { return "neg"; } else if x == 0 { return "zero"; } else { return "pos"; } } print(f(-1), f(0), f(5));'
        self.assertEqual(self.out(src), "neg zero pos\n")

    def test_try_catch_and_throw(self):
        self.assertEqual(self.out('try { throw "boom"; } catch e { print(e["code"], e["message"]); }'), "E_THROWN boom\n")
        self.assertEqual(self.out('try { print(1 / 0); } catch e { print(e["code"]); }'), "E_MATH\n")

    def test_builtins(self):
        src = 'print(join(split("a,b,c", ","), "-"), trim("  x "), sort([3, 1, 2]), slice("hello", 1, 3), contains("hello", "ell"));'
        self.assertEqual(self.out(src), "a-b-c x [1, 2, 3] el true\n")
        self.assertEqual(self.out('print(int("42") + 1, float("1.5"), str(3) + "x", int(3.9), type(print));'), "43 1.5 3x 3 function\n")

    def test_equality_rules(self):
        src = 'print(1 == 1.0, [1, 2] == [1, 2], {"a": 1} == {"a": 1}, true == 1, null == null);'
        self.assertEqual(self.out(src), "false true true false true\n")

    def test_error_has_position_and_is_json(self):
        res = self.run_src("let x = 1;\nprint(y);")
        err = res["error"]
        self.assertEqual((err["code"], err["line"], err["column"]), ("E_NAME", 2, 7))
        self.assertEqual(set(err), {"code", "message", "line", "column"})
        json.dumps(res)  # the whole result must be JSON-serializable

    def test_syntax_error_position(self):
        err = self.run_src("let = 5;")["error"]
        self.assertEqual((err["code"], err["line"], err["column"]), ("E_SYNTAX", 1, 5))

    def test_no_implicit_conversions(self):
        for src in ['print(1 + "a");', "print(1 + 1.0);", 'print("a" + 1);', "if 1 { }", "print(not 0);",
                    "print(true + true);", "print(1 and true);", 'print([1] < [2]);']:
            self.assertEqual(self.code(src), "E_TYPE", src)

    def test_math_errors(self):
        self.assertEqual(self.code("print(1 / 0);"), "E_MATH")
        self.assertEqual(self.code("print(9223372036854775807 + 1);"), "E_MATH")
        self.assertEqual(self.code("print(1.5 % 0.0);"), "E_MATH")

    def test_static_syntax_rules(self):
        for src in ["print(1 < 2 < 3);", "return 1;", "break;", "fn f() { break; } f();", "let x = [1, 2,];"]:
            self.assertEqual(self.code(src), "E_SYNTAX", src)

    def test_runtime_error_codes(self):
        cases = {
            "fn f(a) { } f();": "E_ARITY",
            "let x = [1]; print(x[5]);": "E_INDEX",
            'let m = {}; print(m["k"]);': "E_KEY",
            'print(int("4x"));': "E_VALUE",
            "let a = 1; let a = 2;": "E_NAME",
            "print(1(2));": "E_TYPE",
            "z = 1;": "E_NAME",
        }
        for src, code in cases.items():
            self.assertEqual(self.code(src), code, src)

    def test_fatal_errors_are_not_catchable(self):
        res = self.run_src('try { while true { } } catch e { print("caught"); }', cpu_steps=5000)
        self.assertEqual(res["error"]["code"], "E_STEPS")
        self.assertEqual(res["output"], "")

    def test_determinism(self):
        src = 'let m = {}; for i in range(20) { m[str(i)] = i * i; } print(m, sort(keys(m)));'
        self.assertEqual(self.out(src), self.out(src))
