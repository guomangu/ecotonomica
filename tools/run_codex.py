from __future__ import annotations

import os
import shutil
import sys
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
if str(BASE_DIR) not in sys.path:
    sys.path.insert(0, str(BASE_DIR))

from tools.runtime_config import build_codex_command, load_runtime_config  # noqa: E402


def main() -> None:
    codex = shutil.which("codex")
    if not codex:
        raise SystemExit("Codex CLI est introuvable. Lance ./install.sh.")
    config = load_runtime_config(BASE_DIR)
    command = build_codex_command(codex, config, ["-C", str(BASE_DIR), *sys.argv[1:]])
    os.chdir(BASE_DIR)
    os.execvpe(codex, command, os.environ.copy())


if __name__ == "__main__":
    main()
