import copy
import io
import math
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path

from hexss.pyconfig import Config, ConfigOps


class TestPyConfig(unittest.TestCase):
    def setUp(self) -> None:
        self._tmpdir = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmpdir.name)

    def tearDown(self) -> None:
        self._tmpdir.cleanup()

    def test_init_nested_dirs_and_default_loaded_immediately(self) -> None:
        cfg_path = self.tmp / "a" / "b" / "config.py"
        cfg = Config(cfg_path, default="title = 'สวัสดี'\nusers = ['alice']\n")
        self.assertEqual(cfg.title, "สวัสดี")
        cfg.users.append("bob")

        cfg2 = Config(cfg_path)
        self.assertEqual(cfg2.users, ["alice", "bob"])

    def test_init_supports_positional_and_default_text_keyword(self) -> None:
        p1 = self.tmp / "c1.py"
        c1 = Config(p1, "x = 10\n")
        self.assertEqual(c1.x, 10)

        p2 = self.tmp / "c2.py"
        c2 = Config(p2, default_text="y = 20\n")
        self.assertEqual(c2.y, 20)

    def test_literal_types_round_trip(self) -> None:
        cfg_path = self.tmp / "types.py"
        cfg = Config(cfg_path)
        cfg.i = 42
        cfg.f = 3.14
        cfg.f_nan = float("nan")
        cfg.f_inf = float("inf")
        cfg.f_ninf = float("-inf")
        cfg.z = 3 + 2j
        cfg.s = "hello # not comment"
        cfg.b = b"abc"
        cfg.flag = True
        cfg.none_val = None
        cfg.empty_set = set()
        cfg.pair_set = {(1, 2), (3, 4)}
        cfg.single_tuple = (42,)
        cfg.empty_tuple = ()

        reloaded = Config(cfg_path)
        self.assertEqual(reloaded.i, 42)
        self.assertEqual(reloaded.f, 3.14)
        self.assertTrue(math.isnan(reloaded.f_nan))
        self.assertEqual(reloaded.f_inf, float("inf"))
        self.assertEqual(reloaded.f_ninf, float("-inf"))
        self.assertEqual(reloaded.z, 3 + 2j)
        self.assertEqual(reloaded.s, "hello # not comment")
        self.assertEqual(reloaded.b, b"abc")
        self.assertIs(reloaded.flag, True)
        self.assertIsNone(reloaded.none_val)
        self.assertEqual(reloaded.empty_set, set())
        self.assertEqual(reloaded.pair_set, {(1, 2), (3, 4)})
        self.assertEqual(reloaded.single_tuple, (42,))
        self.assertIsInstance(reloaded.single_tuple, tuple)
        self.assertEqual(reloaded.empty_tuple, ())

        # repr() must not raise TypeError on set/complex/bytes
        self.assertIn("pair_set", repr(reloaded))

    def test_nested_mutations_and_in_place_operators_autosave(self) -> None:
        cfg_path = self.tmp / "mut.py"
        cfg = Config(cfg_path)
        cfg.items = []
        cfg.items.append({"count": 1})
        cfg.items[0]["count"] = 2

        cfg.tuple_with_list = ([1, 2],)
        cfg.tuple_with_list[0].append(3)

        cfg.settings = {"a": 1}
        cfg.settings |= {"b": {"nested": 10}}
        cfg.settings["b"]["nested"] = 20

        cfg.tags = {"x", "y"}
        cfg.tags |= {"z"}
        cfg.tags -= {"x"}

        reloaded = Config(cfg_path)
        self.assertEqual(reloaded.items, [{"count": 2}])
        self.assertEqual(reloaded.tuple_with_list, ([1, 2, 3],))
        self.assertEqual(reloaded.settings, {"a": 1, "b": {"nested": 20}})
        self.assertEqual(reloaded.tags, {"y", "z"})

    def test_computed_expressions_not_overwritten_and_cached(self) -> None:
        cfg_path = self.tmp / "computed.py"
        cfg = Config(cfg_path)
        cfg.base_port = 5000
        cfg._ops.set_expr("api_port", "base_port + 1")
        cfg._ops.set_expr("marker", "object()")

        # Saving another literal must not overwrite `api_port = base_port + 1`
        cfg.other = "ok"
        text = cfg_path.read_text(encoding="utf-8")
        self.assertIn("api_port = base_port + 1", text)
        self.assertEqual(cfg.api_port, 5001)

        # Cached computed object keeps identity across reads
        self.assertIs(cfg.marker, cfg.marker)

        # Updating base_port invalidates cache so computed value reflects new base_port
        cfg.base_port = 6000
        self.assertEqual(cfg.api_port, 6001)

    def test_conditional_assignment_readable_and_not_duplicated(self) -> None:
        cfg_path = self.tmp / "cond.py"
        cfg_path.write_text(
            "flag = False\n"
            "if flag:\n"
            "    mode = 'prod'\n"
            "else:\n"
            "    mode = 'dev'\n",
            encoding="utf-8",
        )
        cfg = Config(cfg_path)
        self.assertEqual(cfg.mode, "dev")

        cfg.extra = 123
        text = cfg_path.read_text(encoding="utf-8")
        self.assertEqual(text.count("mode = 'dev'"), 1)
        self.assertIn("extra = 123", text)

    def test_ensure_import_merges_deduplicates_and_preserves_references(self) -> None:
        cfg_path = self.tmp / "imports.py"
        cfg_path.write_text('"""Single-line docstring."""\n\nusers = ["a"]\n', encoding="utf-8")
        cfg = Config(cfg_path)
        users_ref = cfg.users

        cfg._ops.ensure_import(
            "from pathlib import Path",
            "os, sys",
            "from typing import Dict, List",
            "from typing import Optional as Opt",
        )
        # Re-run with overlapping imports and partial `import os, json`
        cfg._ops.ensure_import(
            "from typing import Optional as Opt",
            "from typing import Any",
            "import os, json",
        )

        text = cfg_path.read_text(encoding="utf-8")
        self.assertEqual(text.count("from typing import"), 1)
        self.assertIn("Dict", text)
        self.assertIn("List", text)
        self.assertIn("Optional as Opt", text)
        self.assertIn("Any", text)
        self.assertIn("import json", text)
        self.assertTrue(text.startswith('"""Single-line docstring."""'))

        # Existing TrackedList reference must still save properly
        users_ref.append("b")
        self.assertEqual(Config(cfg_path).users, ["a", "b"])

    def test_ensure_import_comments_multiline_and_relative(self) -> None:
        cfg_path = self.tmp / "rel_imports.py"
        cfg_path.write_text(
            "from collections import deque  # first\n"
            "from typing import (\n"
            "    Dict,\n"
            ")  # end\n",
            encoding="utf-8",
        )
        cfg = Config(cfg_path)
        cfg._ops.ensure_import("from collections import Counter", "from typing import List, Tuple")
        text = cfg_path.read_text(encoding="utf-8")
        self.assertIn("from collections import deque, Counter # first", text)
        self.assertIn("List, Tuple", text)
        self.assertIn("# end", text)

        # Verify relative import dot preservation in _ops.ensure_import
        rel_path = self.tmp / "relative.py"
        rel_path.write_text("", encoding="utf-8")
        rel_cfg = Config(rel_path)
        rel_path.write_text("from . import alpha\n", encoding="utf-8")
        rel_cfg._ops.ensure_import("from . import beta")
        self.assertIn("from . import alpha, beta", rel_path.read_text(encoding="utf-8"))

    def test_save_preserves_annotations_comments_and_delattr(self) -> None:
        cfg_path = self.tmp / "annot.py"
        cfg_path.write_text(
            'port: int = 5000  # server port\n'
            'note = """a" # b"""  # triple\n'
            "a = 1; b = 2\n",
            encoding="utf-8",
        )
        cfg = Config(cfg_path)
        cfg.port = 8080
        cfg.a = 10
        text = cfg_path.read_text(encoding="utf-8")
        self.assertIn("port: int = 8080 # server port", text)
        self.assertIn("note = 'a\" # b'", text)
        self.assertIn("# triple", text)
        self.assertIn("a = 10", text)
        self.assertIn("b = 2", text)

        del cfg.port
        self.assertIsNone(cfg.port)
        self.assertNotIn("port", cfg_path.read_text(encoding="utf-8"))

    def test_validation_dunder_and_backward_compat_methods(self) -> None:
        cfg_path = self.tmp / "compat.py"
        cfg = Config(cfg_path)

        with self.assertRaises(AttributeError):
            _ = cfg.__deepcopy__

        # copy.deepcopy shouldn't fail with `'NoneType' object is not callable`
        copied = copy.copy(cfg)
        self.assertIsInstance(copied, Config)

        with self.assertRaises(ValueError):
            setattr(cfg, "bad-key", 1)

        with self.assertRaises(TypeError):
            cfg.bad_val = Path(".")

        # _ops is read-only and bound to the Config instance
        self.assertIsInstance(cfg._ops, ConfigOps)
        with self.assertRaises(AttributeError):
            cfg._ops = 123
        with self.assertRaises(AttributeError):
            del cfg._ops

        # Backward-compat method aliases & _ops helpers
        cfg._ensure_import("pathlib")
        cfg._update_block("root", "pathlib.Path('.')")
        cfg._update(["nested", "x"], 7)
        cfg._ops.set_nested(["nested", "y"], 8)

        buf = io.StringIO()
        with redirect_stdout(buf):
            cfg._ops.pprint("Title")
            cfg._pprint(head="LegacyHead")
        self.assertIn("Title", buf.getvalue())
        self.assertIn("LegacyHead", buf.getvalue())
        self.assertEqual(cfg.nested, {"x": 7, "y": 8})
        self.assertEqual(cfg.root, Path("."))

        # External file edit + reload()
        cfg_path.write_text("reloaded_val = 99\n", encoding="utf-8")
        cfg._ops.reload()
        self.assertEqual(cfg.reloaded_val, 99)


if __name__ == "__main__":
    unittest.main()
