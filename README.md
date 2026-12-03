# HexSS

[![pypi](https://badge.fury.io/py/hexss.svg)](https://pypi.python.org/pypi/hexss) [![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](https://opensource.org/licenses/MIT) [![Downloads](https://pepy.tech/badge/hexss)](https://pepy.tech/project/hexss) [![Socket Badge](http://socket.dev/api/badge/pypi/package/hexss)](http://socket.dev/pypi/package/hexss)

**HexSS** is a cross-platform Python toolkit and CLI manager designed for Windows, Linux, and Raspberry Pi. It combines
an interactive terminal manager for built-in web servers with modular utilities for system administration, networking,
computer vision, UI automation, hardware communication, and configuration management.

---

## Table of Contents

- [Features](#features)
- [Installation](#installation)
    - [Virtual Environment (Recommended)](#virtual-environment-recommended)
    - [System / Raspberry Pi Environment](#system--raspberry-pi-environment)
    - [Optional Dependencies](#optional-dependencies)
- [Quick Start: CLI & Interactive Manager](#quick-start-cli--interactive-manager)
    - [Interactive Menu](#interactive-menu)
    - [General CLI Commands](#general-cli-commands)
    - [Managing Built-in Servers](#managing-built-in-servers)
- [Built-in Servers](#built-in-servers)
- [Python API & Modules](#python-api--modules)
    - [Module Reference](#module-reference)
    - [Code Examples](#code-examples)
- [Configuration & Data Directory](#configuration--data-directory)
- [Examples](#examples)
- [Development & Testing](#development--testing)
- [Contributing](#contributing)
- [License](#license)
- [Contact](#contact)

---

## Features

- **Interactive CLI & Server Manager:** Launch, stop, restart, inspect, and configure autostart on boot (Windows
  Startup / Linux `systemd --user` or `crontab`) from a single `hexss` command.
- **Built-in Web Applications:** Ready-to-run servers for file management, multi-camera streaming & flow execution,
  dataset labeling, and WebRTC/HTTP frame publishing.
- **Zero-Bloat Packaging:** Core installation has no mandatory third-party dependencies; modules verify and optionally
  install required packages at runtime via `hexss.check_packages(...)`.

---

## Installation

### Virtual Environment (Recommended)

**Linux / macOS:**

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install hexss
```

**Windows (PowerShell):**

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install hexss
```

### System / Raspberry Pi Environment

1. Install globally (for PEP 668 managed Python environments such as Raspberry Pi OS):

   ```bash
   pip install hexss --break-system-packages
   ```

2. Add the local user bin directory to `PATH` on Linux if `hexss` is not found:

   ```bash
   export PATH="$PATH:$HOME/.local/bin"
   ```

### Optional Dependencies

HexSS sets `install_requires=[]` in `setup.py` so the base package stays lightweight. Submodules and built-in servers
declare their own runtime requirements with `hexss.check_packages(...)` and will either notify you of missing packages
or install them automatically inside your active environment (or globally when `venv_only=False` is used by built-in
servers).

---

## Quick Start: CLI & Interactive Manager

### Interactive Menu

Run `hexss` without arguments to open the arrow-key interactive menu:

```bash
hexss
```

From the menu you can:

- View live port states for each server (`[running :port]`, `[in use :port]`, `[stopped :port]`)
- Start servers in foreground or background, stop/restart them, clear busy ports, or open them in a browser
- Toggle user autostart on boot (`[ON]` / `[OFF]`)
- Inspect and edit configuration files (`config`) or print environment/path diagnostics (`details`)

### General CLI Commands

| Command                        | Description                                                        |
|:-------------------------------|:-------------------------------------------------------------------|
| `hexss`                        | Open the interactive terminal menu                                 |
| `hexss -v` / `hexss --version` | Show HexSS version, main Python path, and Python version           |
| `hexss -u` / `hexss --upgrade` | Upgrade `hexss` via pip                                            |
| `hexss details`                | Print system info, proxy settings, and resolved Python/HexSS paths |
| `hexss config`                 | Interactively select and view a JSON config file                   |
| `hexss config <key>`           | View a config value (supports dot notation, e.g. `proxies.http`)   |
| `hexss config <key> <value>`   | Update a config key (`-T` / `--text` forces string parsing)        |
| `hexss hostname`               | Print the machine hostname                                         |
| `hexss username`               | Print the current username                                         |
| `hexss system`                 | Print the OS name (`Windows`, `Linux`, `Darwin`)                   |

### Managing Built-in Servers

Each server runs in the **foreground by default** and supports both underscore and hyphenated subcommand names:

```bash
# File Manager Server
hexss file_manager_server
hexss file_manager_server --background --host 127.0.0.1 --port 2001

# Camera Server
hexss camera_server --background --profile default
hexss camera_server --host 0.0.0.0 --port 2002

# Labeler Server
hexss labeler_server --background --host 0.0.0.0 --port 2003

# Frame Publisher Server
hexss frame_publisher_server --background --host 0.0.0.0 --port 2004
```

**Common server flags:**

| Flag                        | Applies To      | Description                                                     |
|:----------------------------|:----------------|:----------------------------------------------------------------|
| `--host <addr>`             | All servers     | Bind host address (default `0.0.0.0`)                           |
| `--port <num>`              | All servers     | Listen port                                                     |
| `--profile <name>`          | `camera_server` | Startup profile name                                            |
| `-b`, `--background`        | All servers     | Start server detached in background                             |
| `-f`, `--foreground`        | All servers     | Run in the foreground (default)                                 |
| `-k`, `--kill-port-process` | All servers     | Terminate any process occupying the target port before starting |
| `--stop`                    | All servers     | Stop the running server                                         |
| `--autostart {on,off}`      | All servers     | Enable or disable user autostart on boot                        |

---

## Built-in Servers

| Server                     | CLI Subcommand           | Default Port | Module                      | Description                                                                                                                            |
|:---------------------------|:-------------------------|:-------------|:----------------------------|:---------------------------------------------------------------------------------------------------------------------------------------|
| **File Manager Server**    | `file_manager_server`    | `2001`       | `hexss.file_manager_server` | Web-based file browser, editor, upload/download, archive streaming, trash retention, and optional password / CIDR allowlist protection |
| **Camera Server**          | `camera_server`          | `2002`       | `hexss.camera_server`       | Multi-camera manager with startup profiles, flow execution, live SSE events, and REST API                                              |
| **Labeler Server**         | `labeler_server`         | `2003`       | `hexss.draw_app2`           | Web UI for image/video annotation, detection prediction, and dataset export (e.g., YOLO format)                                        |
| **Frame Publisher Server** | `frame_publisher_server` | `2004`       | `hexss.frame_publisher`     | FastAPI + `aiortc` server for publishing and viewing live frames over WebRTC / HTTP                                                    |

> **Security Note:** When binding `file_manager_server` to `0.0.0.0` on a shared network, configure `password` and/or
> `allowed_networks` in its config file (`file_manager_server.py` inside the HexSS config directory) to restrict access.

---

## Python API & Modules

### Module Reference

| Category                    | Modules                                                                                             | Highlights                                                                                                                                                                  |
|:----------------------------|:----------------------------------------------------------------------------------------------------|:----------------------------------------------------------------------------------------------------------------------------------------------------------------------------|
| **Core & Config**           | `hexss`, `config`, `env`, `json`, `path`, `pyconfig`, `python`, `string`, `constants`               | System metadata, `check_packages`/`install`/`upgrade`, atomic JSON load/update, live-tracked Python config files (`Config`), path & UNC share helpers, ANSI terminal colors |
| **Web Servers & UI**        | `camera_server`, `file_manager_server`, `frame_publisher`, `draw_app`, `draw_app2`, `control_robot` | Built-in Flask/FastAPI web apps for cameras, files, annotation, frame streaming, and robot control                                                                          |
| **System & Input**          | `windows`, `raspberrypi`, `keyboard`, `mouse`, `memory`, `kill`                                     | Windows admin/Wi-Fi/hotspot helpers, process/memory scanner & pointer scanner, cross-platform keyboard/mouse hooks & control, process termination                           |
| **Networking & Hardware**   | `network`, `download`, `serial`, `modbus`, `protocol`                                               | Local IPv4 discovery, port checks & port process killer, HTTP/GitHub downloaders, serial/Modbus helpers, custom protocols                                                   |
| **Vision & Geometry**       | `image`, `image2`, `box`, `polygon`                                                                 | Image capture/processing/drawing helpers, classifiers & detectors, bounding box & polygon utilities                                                                         |
| **Concurrency & Dev Tools** | `threading`, `thread_manager`, `git`, `github`, `num`, `numpy`, `pandas`, `latex`                   | Thread manager web dashboard & multithreading helpers, Git/GitHub automation, numeric/LaTeX utilities                                                                       |

### Code Examples

#### 1. Check and Auto-Install Packages

```python
import hexss

# Verify a single package (exits with a message if missing)
hexss.check_packages('numpy')

# Check multiple packages with version constraints and auto-install in a venv
hexss.check_packages(
    'numpy',
    'opencv-python',
    'googletrans==4.0.0rc1',
    auto_install=True,
)

import numpy
import cv2
import googletrans
```

#### 2. Python-Based Tracked Config (`hexss.pyconfig`)

```python
from hexss.pyconfig import Config

cfg = Config('settings.py')
cfg.host = cfg.host or '0.0.0.0'
cfg.port = cfg.port or 5000
```

#### 3. System & Environment Inspection

```python
import hexss

print('Version :', hexss.__version__)
print('OS      :', hexss.system)
print('Host    :', hexss.hostname)
print('User    :', hexss.username)
print('HexSS   :', hexss.hexss_dir)
```

---

## Configuration & Data Directory

HexSS stores user configuration files, server logs, and autostart launchers in a platform-specific directory returned by
`hexss.get_hexss_dir()`:

- **Windows:** `%APPDATA%\hexss` (typically `C:\Users\<user>\AppData\Roaming\hexss`)
- **Linux / macOS:** `~/.config/hexss`

Inside this directory:

- `config/` — JSON and Python configuration files (e.g., `proxies.json`, `camera_server/cfg.py`,
  `file_manager_server.py`, `frame_publisher_server.json`)
- `logs/` — Background and autostart server logs (`camera_server.log`, `file_manager_server.log`, etc.)
- `autostart/` — Generated launcher scripts managed by `--autostart on|off`



---

## Examples

Runnable examples for individual modules are available in the [`hexss_example/`](hexss_example) directory, covering:

- `camera_server`
- `download`
- `env`
- `file_manager_server`
- `frame_publisher`
- `git` & `github`
- `image`
- `keyboard` & `mouse`
- `memory`
- `network`
- `protocol`
- `pyconfig`
- `thread_manager`

---

## Development & Testing

Clone the repository and install in editable mode:

```bash
git clone https://github.com/hexs/hexss.git
cd hexss
python -m venv .venv
# Activate the virtual environment, then:
pip install -e .
```

Run the test suite with `pytest`:

```bash
pip install pytest
pytest
```

---

## Contributing

Contributions are welcome! If you encounter any issues or have suggestions,
please [open an issue](https://github.com/hexs/hexss/issues) or submit a pull request.

---

## License

This project is licensed under the [MIT License](LICENSE).

---

## Contact

For questions or support, please reach out via GitHub: [hexs](https://github.com/hexs).
