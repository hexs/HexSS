from hexss.pyconfig import Config

cfg = Config()
cfg.x = 1
cfg._ops.set_expr("x", "30 # comment")
cfg.y = 2.06
cfg.z = 3 + 2j
cfg.a = "abc"
cfg.b = b"abc"
cfg.c = True
cfg.users = ["alice", "bob"]
cfg.users.append("charlie")
cfg.settings = {"theme": "dark", "retries": 3}
cfg.settings["theme"] = "light"
cfg._ops.ensure_import(
    "from pathlib import Path",
    "os, sys, json",
    "from typing import Dict, List",
    "from typing import Optional as Opt",
)
cfg._ops.set_expr("base_dir", "Path(__file__).parent")
cfg._ops.set_nested(["rects", "r1", "x"], 15)
cfg._ops.set_nested(["rects", "r1", "y"], 15)

print(cfg)
