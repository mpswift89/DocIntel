#!/usr/bin/env python3
"""Integrator Desk command line: read the cases, try them on copies of the projects, prove them, build the app's data.

    python3 tools/desk.py list
    python3 tools/desk.py practice CM-03     a private copy of the project to solve the case yourself
    python3 tools/desk.py check CM-03        run the case's checks in your copy
    python3 tools/desk.py solve CM-03        apply the written solution to your copy
    python3 tools/desk.py verify [CM-03 …]   prove cases: the test fails before the change and passes after it
    python3 tools/desk.py build              content/ -> App/Resources/content.json

It never writes to the real projects. Copies live in ~/AIJOB/practice/<case>. Only the standard library is used,
so the Python that comes with Xcode's tools (3.9) is enough.
"""

from __future__ import annotations

import argparse
import concurrent.futures as cf
import datetime as dt
import hashlib
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import time
from pathlib import Path

HERE = Path(__file__).resolve().parents[1]
CONTENT = HERE / "content"
ROOT = Path(os.environ.get("DESK_ROOT") or HERE.parent)
PRACTICE = ROOT / "practice"
VERIFIED = CONTENT / "verified.json"
FENCE = re.compile(r"^```(\w*)\n(.*?)^```$", re.M | re.S)
HEAD = re.compile(r"^## (.+)$", re.M)
STEP = re.compile(r"^(Edit|Create|Test|Run) `(.+)`$")
REQUIRED = ("id", "platform", "customer", "title", "area", "size", "level", "priority", "tags")
SECTIONS = {"Request": "request", "In short": "summary", "Ask first": "ask", "Approach": "approach", "Check": "check",
            "Tell the customer": "reply", "Release": "release", "Watch out": "risks", "Go further": "further"}


class DeskError(Exception):
    pass


# ------------------------------------------------------------------------------------------------ reading
def platforms() -> dict:
    return {p["id"]: p for p in json.loads((CONTENT / "platforms.json").read_text("utf-8"))}


def parse_case(path: Path) -> dict:
    text = path.read_text("utf-8")
    m = re.match(r"---\n(.*?)\n---\n", text, re.S)
    if not m:
        raise DeskError(f"{path.name}: no front matter")
    case: dict = {}
    for line in m.group(1).splitlines():
        key, _, value = line.partition(":")
        case[key.strip()] = value.strip()
    missing = [k for k in REQUIRED if not case.get(k)]
    if missing:
        raise DeskError(f"{path.name}: missing {', '.join(missing)}")
    case["tags"] = [t.strip() for t in case["tags"].split(",") if t.strip()]
    case["steps"] = []
    body = text[m.end():]
    # headings inside code blocks do not count
    masked = FENCE.sub(lambda f: re.sub(r"[^\n]", " ", f.group(0)), body)
    heads = list(HEAD.finditer(masked))
    for i, h in enumerate(heads):
        name = body[h.start(1):h.end(1)].strip()
        part = body[h.end():heads[i + 1].start() if i + 1 < len(heads) else len(body)].strip("\n")
        step = STEP.match(name)
        if step:
            case["steps"].append(parse_step(path, step.group(1).lower(), step.group(2), part))
        elif name in SECTIONS:
            case[SECTIONS[name]] = part.strip()
        else:
            raise DeskError(f"{path.name}: unknown section '{name}'")
    for key in SECTIONS.values():
        if not case.get(key):
            raise DeskError(f"{path.name}: section for '{key}' is missing")
    block = FENCE.search(case["check"])
    if not block:
        raise DeskError(f"{path.name}: Check needs a code block")
    case["check_commands"] = [ln for ln in block.group(2).splitlines() if ln.strip()]
    if not any(s["kind"] == "test" for s in case["steps"]):
        raise DeskError(f"{path.name}: no Test step")
    return case


def parse_step(path: Path, kind: str, target: str, part: str) -> dict:
    blocks = [(b.group(1), b.group(2)) for b in FENCE.finditer(part)]
    step: dict = {"kind": kind, "target": target, "note": FENCE.sub("", part).strip()}
    if kind == "run":
        return step
    if kind == "edit":
        langs = [lang for lang, _ in blocks]
        if not blocks or langs != ["find", "replace"] * (len(blocks) // 2):
            raise DeskError(f"{path.name}: {target}: edits need find/replace pairs, got {langs}")
        # the last line break belongs to the fence, so an edit can also replace part of a line
        texts = [b[:-1] if b.endswith("\n") else b for _, b in blocks]
        step["edits"] = [{"find": texts[i], "replace": texts[i + 1]} for i in range(0, len(texts), 2)]
        return step
    if len(blocks) != 1:
        raise DeskError(f"{path.name}: {target}: a new file needs exactly one block")
    step["content"] = blocks[0][1]
    return step


def load_cases() -> dict:
    cases: dict = {}
    for path in sorted((CONTENT / "cases").glob("*.md")):
        case = parse_case(path)
        if case["id"] in cases:
            raise DeskError(f"duplicate case {case['id']}")
        if not path.name.startswith(case["id"]):
            raise DeskError(f"{path.name}: the file name must start with {case['id']}")
        cases[case["id"]] = case
    return cases


def pick(cases: dict, case_id: str) -> dict:
    case = cases.get(case_id.upper())
    if case is None:
        raise DeskError(f"there is no case {case_id}; see `desk.py list`")
    return case


# ------------------------------------------------------------------------------------------------ copies
def run(cmd, cwd: Path, *, quiet: bool = True, timeout: int = 900) -> tuple:
    env = {k: v for k, v in os.environ.items() if k not in ("VIRTUAL_ENV", "PYTHONPATH")}
    env["PATH"] = os.pathsep.join([env.get("PATH", ""), "/opt/homebrew/bin", "/usr/local/bin",
                                   str(Path.home() / ".local/bin")])
    kw = dict(shell=isinstance(cmd, str), cwd=str(cwd), env=env, timeout=timeout, stdin=subprocess.DEVNULL)
    if quiet:
        r = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, errors="replace", **kw)
        return r.returncode, r.stdout
    return subprocess.run(cmd, **kw).returncode, ""


def source_of(platform: dict) -> Path:
    """The project's folder. In the DocIntel repository, DocIntel is the root and the others are folders inside it."""
    beside = ROOT / platform["folder"]
    return ROOT if not beside.exists() and (ROOT / "src" / platform["folder"]).is_dir() else beside


def copy_project(platform: dict, dest: Path) -> None:
    """Copy what git tracks plus new files that are not ignored: no .venv, no .env, no databases."""
    src = source_of(platform)
    others = {p["folder"] for p in platforms().values()} | {HERE.name, "practice"}
    code, out = run(["git", "ls-files", "-coz", "--exclude-standard"], src)
    if code:
        raise DeskError(f"{src} is not a git project: {out}")
    for name in filter(None, out.split("\0")):
        a, b = src / name, dest / name
        if name.split("/")[0] in others:
            continue  # another project inside this one
        if not a.exists() and not a.is_symlink():
            continue  # deleted but still tracked
        b.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(a, b, follow_symlinks=False)
    git = ["git", "-c", "user.name=desk", "-c", "user.email=desk@example.com", "-c", "commit.gpgsign=false"]
    run(["git", "init", "-q"], dest)
    run(["git", "add", "-A"], dest)
    code, out = run([*git, "commit", "-qm", "Starting point"], dest)
    if code:
        raise DeskError(out)


def setup(platform: dict, dest: Path) -> None:
    for cmd in platform["setup"]:
        code, out = run(cmd, dest)
        if code:
            raise DeskError(f"setup failed: {cmd}\n{out[-2000:]}")


def apply(case: dict, dest: Path, *, only_tests: bool = False, skip_tests: bool = False) -> None:
    for step in case["steps"]:
        if (only_tests and step["kind"] != "test") or (skip_tests and step["kind"] == "test"):
            continue
        if step["kind"] == "run":
            code, out = run(step["target"], dest)
            if code:
                raise DeskError(f"`{step['target']}` failed:\n{out[-3000:]}")
            continue
        path = dest / step["target"]
        if step["kind"] in ("create", "test"):
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(step["content"], "utf-8")
            continue
        text = path.read_text("utf-8")
        for edit in step["edits"]:
            n = text.count(edit["find"])
            if n != 1:
                raise DeskError(f"{step['target']}: the text to change was found {n} times, expected 1:\n{edit['find'][:300]}")
            text = text.replace(edit["find"], edit["replace"])
        path.write_text(text, "utf-8")


# ------------------------------------------------------------------------------------------------ proving
def fingerprint(case: dict) -> str:
    return hashlib.sha256(json.dumps([case["steps"], case["check_commands"]], sort_keys=True).encode()).hexdigest()[:16]


def verify(case: dict, platform: dict, *, full: bool, keep: bool) -> dict:
    started = time.time()
    dest = Path(tempfile.mkdtemp(prefix=f"desk-{case['id']}-"))
    result: dict = {"ok": False, "fingerprint": fingerprint(case), "checked_on": dt.date.today().isoformat()}
    try:
        copy_project(platform, dest)
        setup(platform, dest)
        apply(case, dest, only_tests=True)
        before = [run(c, dest) for c in case["check_commands"]]
        if all(code == 0 for code, _ in before):
            raise DeskError("the checks already pass without the change, so they prove nothing")
        apply(case, dest, skip_tests=True)
        for cmd in case["check_commands"] + (platform["regression"] if full else []):
            code, out = run(cmd, dest)
            if code:
                raise DeskError(f"`{cmd}` failed after the change:\n{out[-1500:]}")
        run(["git", "add", "-A", "-N", "."], dest)
        _, diff = run(["git", "diff", "--no-color", "--no-ext-diff"], dest)
        result.update(ok=True, full=full, diff=diff)
    except (DeskError, subprocess.TimeoutExpired) as exc:
        result["error"] = str(exc)
    finally:
        result["seconds"] = round(time.time() - started, 1)
        if keep:
            result["folder"] = str(dest)
        else:
            shutil.rmtree(dest, ignore_errors=True)
    return result


def cmd_verify(args) -> int:
    cases, plats = load_cases(), platforms()
    chosen = [pick(cases, c) for c in args.cases] or list(cases.values())
    fresh: dict = {}
    failed = 0
    with cf.ThreadPoolExecutor(args.jobs) as pool:
        jobs = {pool.submit(verify, c, plats[c["platform"]], full=not args.quick, keep=args.keep): c for c in chosen}
        for job in cf.as_completed(jobs):
            case, r = jobs[job], job.result()
            print(f"{'PASS' if r['ok'] else 'FAIL'}  {case['id']}  {r['seconds']:>6.1f}s  {case['title']}", flush=True)
            if r.get("folder"):
                print("      " + r["folder"])
            if not r["ok"]:
                failed += 1
                print("      " + r["error"].replace("\n", "\n      "), flush=True)
            if not args.quick or not r["ok"]:
                fresh[case["id"]] = {k: v for k, v in r.items() if k != "folder"}
    done = {**(json.loads(VERIFIED.read_text("utf-8")) if VERIFIED.exists() else {}), **fresh}
    VERIFIED.write_text(json.dumps({k: done[k] for k in sorted(done) if k in cases}, indent=1, ensure_ascii=False) + "\n", "utf-8")
    print(f"{len(chosen) - failed} of {len(chosen)} cases proven")
    return 1 if failed else 0


# ------------------------------------------------------------------------------------------------ practising
def folder_for(case: dict) -> Path:
    return PRACTICE / case["id"]


def stop(*_) -> None:
    signal.signal(signal.SIGTERM, signal.SIG_IGN)
    os.killpg(0, signal.SIGTERM)  # the programs started from here
    raise SystemExit("Stopped.")


def cmd_practice(args) -> int:
    case = pick(load_cases(), args.case)
    dest = folder_for(case)
    if dest.exists():
        print(f"Your copy already exists: {dest}\nMove or delete that folder yourself to start again.")
        return 1
    platform = platforms()[case["platform"]]
    print(f"Copying {platform['name']} to {dest} …", flush=True)
    dest.mkdir(parents=True)
    try:
        copy_project(platform, dest)
        print("Installing dependencies …", flush=True)
        setup(platform, dest)
        apply(case, dest, only_tests=True)
    except BaseException:  # stopped or failed: half a copy looks like a complete one, so it goes away
        shutil.rmtree(dest, ignore_errors=True)
        print("The copy was not finished, so it was removed.", flush=True)
        raise
    print(f"Ready. The case's test is in place and fails until you make the change:\n  cd {dest}")
    for c in case["check_commands"]:
        print(f"  {c}")
    return 0


def existing_copy(case: dict) -> Path:
    dest = folder_for(case)
    if not dest.exists():
        raise DeskError(f"there is no copy yet: python3 tools/desk.py practice {case['id']}")
    return dest


def cmd_check(args) -> int:
    case = pick(load_cases(), args.case)
    dest = existing_copy(case)
    commands = case["check_commands"] + (platforms()[case["platform"]]["regression"] if args.all else [])
    for cmd in commands:
        print(f"$ {cmd}", flush=True)
        code, _ = run(cmd, dest, quiet=False)
        if code:
            print("\nNot yet: read the first error above.")
            return 1
    print("\nAll checks pass.")
    return 0


def cmd_solve(args) -> int:
    case = pick(load_cases(), args.case)
    dest = existing_copy(case)
    _, changed = run(["git", "status", "--porcelain", "--untracked-files=no"], dest)
    if changed.strip():
        print(f"You already changed files in {dest}:\n{changed}Commit or undo them there first; nothing was written.")
        return 1
    apply(case, dest, skip_tests=True)
    print(f"Solution applied in {dest}. See it with: git diff")
    return 0


def cmd_list(_) -> int:
    for c in load_cases().values():
        print(f"{c['id']}  {c['platform']:<10} {c['size']}  {c['title']}")
    return 0


# ------------------------------------------------------------------------------------------------ building
def project_guide(path: Path, cases: set) -> str:
    """A Markdown file of a project, ready for the app: case numbers become links, links to files become plain names."""
    text = re.sub(r"\A# .+\n", "", path.read_text("utf-8"))
    parts = re.split(r"(^```.*?^```$)", text, flags=re.M | re.S)
    for i in range(0, len(parts), 2):  # the odd parts are code
        parts[i] = re.sub(r"\[([^\]]+)\]\((?!https?:)[^)]+\)", r"`\1`", parts[i])
        parts[i] = re.sub(r"\b[A-Z]{2}-\d{2}\b", lambda m: f"[{m[0]}](case:{m[0]})" if m[0] in cases else m[0], parts[i])
        # one paragraph per line: the app does not join lines
    return "".join(parts).strip()


def cmd_build(args) -> int:
    cases, plats = load_cases(), platforms()
    customers = json.loads((CONTENT / "customers.json").read_text("utf-8"))
    known = {c["id"] for c in customers}
    done = json.loads(VERIFIED.read_text("utf-8")) if VERIFIED.exists() else {}
    unproven, out_cases = [], []
    for c in cases.values():
        if c["customer"] not in known or c["platform"] not in plats:
            raise DeskError(f"{c['id']}: unknown customer or platform")
        v = done.get(c["id"])
        proven = bool(v and v["ok"] and v.get("full") and v["fingerprint"] == fingerprint(c))
        if not proven:
            unproven.append(c["id"])
        out_cases.append({**c, "verified_on": v["checked_on"] if proven else None, "diff": v["diff"] if proven else ""})
    guides = []
    for path in sorted((CONTENT / "guides").glob("*.md")):
        m = re.match(r"---\n(.*?)\n---\n", path.read_text("utf-8"), re.S)
        if not m:
            raise DeskError(f"{path.name}: no front matter")
        meta = dict(ln.split(": ", 1) for ln in m.group(1).splitlines())
        body = path.read_text("utf-8")[m.end():].strip()
        if meta.get("source"):  # a guide that lives in a project: "lab LEARN.md"
            platform, name = meta["source"].split(" ", 1)
            body += "\n\n" + project_guide(source_of(plats[platform]) / name, set(cases))
        guides.append({"id": path.stem, "title": meta["title"], "platform": meta.get("platform", ""),
                       "audience": meta["audience"], "language": meta["language"], "order": int(meta["order"]),
                       "body": body})
    data = {"built_on": dt.date.today().isoformat(), "platforms": list(plats.values()), "customers": customers,
            "cases": out_cases, "guides": sorted(guides, key=lambda g: g["order"])}
    target = HERE / "App" / "Resources" / "content.json"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(data, ensure_ascii=False, indent=1) + "\n", "utf-8")
    print(f"{len(out_cases)} cases, {len(guides)} guides, {len(customers)} customers -> {target}")
    if unproven:
        print(f"Not proven since their last edit: {', '.join(unproven)}  (python3 tools/desk.py verify {' '.join(unproven)})")
        return 1 if args.strict else 0
    return 0


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("list").set_defaults(fn=cmd_list)
    for name, fn in (("practice", cmd_practice), ("check", cmd_check), ("solve", cmd_solve)):
        s = sub.add_parser(name)
        s.add_argument("case")
        if name == "check":
            s.add_argument("--all", action="store_true", help="also run the project's whole test suite")
        s.set_defaults(fn=fn)
    s = sub.add_parser("verify")
    s.add_argument("cases", nargs="*")
    s.add_argument("--jobs", type=int, default=4)
    s.add_argument("--quick", action="store_true", help="only the case's own checks, not recorded as proof")
    s.add_argument("--keep", action="store_true", help="keep the temporary copy to look at it")
    s.set_defaults(fn=cmd_verify)
    s = sub.add_parser("build")
    s.add_argument("--strict", action="store_true", help="fail if a case is not proven")
    s.set_defaults(fn=cmd_build)
    args = p.parse_args()
    if os.environ.get("DESK_APP"):  # the app's Stop button also ends the programs started from here
        os.setpgrp()
        signal.signal(signal.SIGTERM, stop)
    try:
        return args.fn(args)
    except DeskError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
