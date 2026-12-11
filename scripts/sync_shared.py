"""Copy shared/transitions.json to the two boards, which each need their own copy at run time.
Run it after editing shared/transitions.json; tests fail while a copy differs."""

import shutil
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SOURCE = ROOT / "shared" / "transitions.json"
COPIES = [ROOT / "src" / "board" / "transitions.json", ROOT / "cloud" / "src" / "transitions.json"]

for target in COPIES:
    if target.parent.exists():
        shutil.copyfile(SOURCE, target)
        print(f"Copied to {target.relative_to(ROOT)}")
