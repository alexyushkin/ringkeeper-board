"""Build the Windows desktop app: one file, dist/RingkeeperBoard.exe.

    uv sync --extra desktop --group build
    uv run python packaging/build_desktop.py
"""

from pathlib import Path

import PyInstaller.__main__

ROOT = Path(__file__).resolve().parent.parent
STATIC = ROOT / "src" / "board" / "static"

PyInstaller.__main__.run([
    str(ROOT / "packaging" / "desktop_entry.py"),
    "--name", "RingkeeperBoard",
    "--onefile",
    "--windowed",  # no console window; output goes to %LOCALAPPDATA%\Ringkeeper Board\board.log
    "--icon", str(STATIC / "favicon.ico"),
    "--add-data", f"{STATIC};board/static",
    "--add-data", f"{ROOT / 'src' / 'board' / 'transitions.json'};board",  # the shared status table
    "--collect-submodules", "uvicorn",
    "--collect-submodules", "board",
    "--collect-submodules", "mcp.server",  # not all of mcp: its command line needs extras we don't ship
    "--collect-submodules", "mcp.shared",
    "--copy-metadata", "mcp",
    "--collect-all", "mcp_types",
    "--collect-submodules", "pystray",
    "--distpath", str(ROOT / "dist"),
    "--workpath", str(ROOT / "build"),
    "--specpath", str(ROOT / "build"),
    "--noconfirm",
    "--clean",
])
