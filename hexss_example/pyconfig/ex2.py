from hexss.pyconfig import Config

# Point Config to your target file
cfg = Config("my_project/config.py")

# (int, float, complex, str, bytes, bool)
cfg.x = 1
cfg.y = 2.06
cfg.z = 3 + 2j
cfg.a = 'abc'
cfg.b = b'abc'
cfg.c = True

# (Lists, Dicts, Sets)
# Initialize a list and a dict
cfg.users = ["alice", "bob"]
cfg.settings = {"theme": "dark", "retries": 3}

# Modify in-place (Triggers auto-save)
cfg.users.append("charlie")
cfg.settings["theme"] = "light"

# Even nested modifications work
cfg.nested = {"a": [1, 2]}
cfg.nested["a"].append(3)

# Make sure imports you’ll need exist (idempotent; merges nicely)
cfg._ensure_import(
    "from keras import Sequential, layers",
    "from pathlib import Path",
    "os, sys, json",
    "from typing import Dict, List",
    "from typing import Optional as Opt",  # merges into any existing typing line
)

# Set simple values (auto-saves on assignment)
cfg.ipv4 = "0.0.0.0"
cfg.port = 5000
cfg.img_size = [100, 100]
cfg.epochs = 100
cfg.batch_size = 64
cfg.validation_split = 0.2
cfg.seed = 456

# Set derived paths and a computed list via _update_block (RHS or full assignment)
cfg._update_block("datasets_path", "Path(__file__).parent / 'datasets'")

cfg._update_block("model_path", "Path(__file__).parent / 'model'")
cfg._update_block(
    "class_names",
    "[p.name for p in datasets_path.iterdir() if p.is_dir()] if datasets_path.exists() else ['a', 'b']"
)
# If datasets/ doesn’t exist yet, it’ll be created on first execution (during load) and retried.

# Add/update your Keras model using just the RHS (will wrap as `model = ...`)
cfg._update_block("model", """
        Sequential([
            layers.Rescaling(1./255, input_shape=(*img_size, 3)),
            layers.Conv2D(16, 3, padding='same', activation='relu'),
            layers.MaxPooling2D(),
            layers.Conv2D(32, 3, padding='same', activation='relu'),
            layers.MaxPooling2D(),
            layers.Conv2D(64, 3, padding='same', activation='relu'),
            layers.MaxPooling2D(),
            layers.Flatten(),
            layers.Dense(128, activation='relu'),
            layers.Dense(len(class_names))
        ])
    """)

# Read back values
print("ipv4:", cfg.ipv4)  # from literals cache
print("port:", cfg.port)
print("img_size:", cfg.img_size)
print("class_names (lazy):", cfg.class_names)  # computed in file, read via execution
print("model object:", type(cfg.model))  # built object (Sequential)

# Optional: If Keras is available, you can do a summary:
cfg.model.build(input_shape=(None, cfg.img_size[0], cfg.img_size[1], 3))
cfg.model.summary()

# In-place mutations auto-save (thanks to SaveList/SaveDict/SaveSet wrappers)
cfg.model_names = ["m1", "m2"]
cfg.model_names.append("m3")  # triggers auto-save without reassigning
print("model_names:", cfg.model_names)

# Nested updates that auto-create parents and save
cfg._update(["rects", "r1", "x"], 15)
cfg._update(["rects", "r1", "y"], 2)
cfg._update(["rects", "r2", "x"], 20)
cfg._update(["rects", "r2", "y"], 60)
print("rects:", cfg.rects)
print(cfg)
