"""Copy the other projects of the suite into this repository, from the folders next to it.

    python3 scripts/sync_suite.py        # then review with git diff, commit and push

Only for the person who develops them in separate folders. It takes what git would take (tracked files, and new files
that are not ignored): never .env, databases or build results. A folder with uncommitted changes here is not touched.
"""

import shutil
import subprocess
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
PROJECTS = ("cargamesh", "llm-round2-lab", "integrator-desk")


def git(*args: str, cwd: Path) -> str:
    return subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, text=True).stdout


for name in PROJECTS:
    src, dest = REPO.parent / name, REPO / name
    if not src.is_dir():
        sys.exit(f"{src} does not exist")
    if dest.exists() and git("status", "--porcelain", "--", name, cwd=REPO).strip():
        sys.exit(f"{name}/ has uncommitted changes in this repository. Commit or undo them first.")
    files = [f for f in git("ls-files", "-coz", "--exclude-standard", cwd=src).split("\0") if f and (src / f).is_file()]
    if dest.exists():
        shutil.rmtree(dest)
    for f in files:
        (dest / f).parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src / f, dest / f)
    print(f"{name}: {len(files)} files")
