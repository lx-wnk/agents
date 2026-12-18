#!/usr/bin/env python3
"""Consistency validator for the agents plugin repo.

Config-only repo: there is no runtime behavior to test, so CI verifies
*consistency* instead. Every check below encodes an invariant that would
otherwise drift silently (roster counts, version sync, manifest paths).

Dependency-free (stdlib only) so CI needs no pip install. Frontmatter is
parsed line-by-line within the leading `---` fence — every field checked is a
single-line scalar, so this is safe without a YAML parser.

Exit code 0 = all invariants hold, 1 = one or more violations (printed).

The version check pins the latest *released* CHANGELOG header (numeric
`## [x.y.z]`); a `## [Unreleased]` section is intentionally skipped, so
edits to shipped artifacts under `[Unreleased]` are not version-guarded
until they land under a released header.
"""

from __future__ import annotations

import json
import re
import shutil
import subprocess
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
AGENTS_DIR = REPO / "subagents"
MARKETPLACE = REPO / ".claude-plugin" / "marketplace.json"
PLUGIN = REPO / ".claude-plugin" / "plugin.json"  # must NOT exist, see check 6
README = REPO / "README.md"
CHANGELOG = REPO / "CHANGELOG.md"
BEST_PRACTICES = REPO / "docs" / "best-practices-agent-creation.md"
PERSIST_SCHEMA = REPO / "schemas" / "persist-block.schema.json"

ALLOWED_MODELS = {"fable", "opus", "sonnet", "haiku", "inherit"}
ALLOWED_EFFORT = {"low", "medium", "high", "xhigh", "max"}
REQUIRED_KEYS = {"name", "version", "description", "tools", "model", "effort", "maxTurns"}

errors: list[str] = []


def fail(msg: str) -> None:
    errors.append(msg)


def parse_frontmatter(path: Path) -> dict[str, str]:
    """Return the first-key:value map from the leading --- fenced block."""
    text = path.read_text(encoding="utf-8")
    if not text.startswith("---"):
        fail(f"{path.name}: missing leading frontmatter fence")
        return {}
    end = text.find("\n---", 3)
    if end == -1:
        fail(f"{path.name}: unterminated frontmatter fence")
        return {}
    block = text[3:end]
    fm: dict[str, str] = {}
    for line in block.splitlines():
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        if ": " in line:
            key, val = line.split(": ", 1)
        elif line.rstrip().endswith(":"):
            key, val = line.rstrip()[:-1], ""
        else:
            continue
        fm[key.strip()] = val.strip().strip('"')
    return fm


def load_json(path: Path):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        fail(f"{path.relative_to(REPO)}: invalid JSON: {exc}")
        return None


def read_text(path: Path) -> str:
    """Read a text file, degrading to a clean fail() (not a traceback) if absent."""
    try:
        return path.read_text(encoding="utf-8")
    except OSError as exc:
        fail(f"{path.relative_to(REPO)}: cannot read: {exc}")
        return ""


# --- 1. manifests + schema parse -------------------------------------------
marketplace = load_json(MARKETPLACE)
load_json(PERSIST_SCHEMA)

# --- 2. per-agent frontmatter ----------------------------------------------
agent_files = sorted(AGENTS_DIR.glob("*.md"))
if not agent_files:
    fail("no agent files found under subagents/")

frontmatters: dict[str, dict[str, str]] = {}
for path in agent_files:
    fm = parse_frontmatter(path)
    frontmatters[path.stem] = fm
    if not fm:
        continue
    missing = REQUIRED_KEYS - fm.keys()
    if missing:
        fail(f"{path.name}: missing frontmatter keys: {', '.join(sorted(missing))}")
    if fm.get("name") and fm["name"] != path.stem:
        fail(f"{path.name}: name '{fm['name']}' != filename stem '{path.stem}'")
    if fm.get("model") and fm["model"] not in ALLOWED_MODELS:
        fail(f"{path.name}: model '{fm['model']}' not in {sorted(ALLOWED_MODELS)}")
    if fm.get("effort") and fm["effort"] not in ALLOWED_EFFORT:
        fail(f"{path.name}: effort '{fm['effort']}' not in {sorted(ALLOWED_EFFORT)}")

count = len(agent_files)

# --- 3. roster count consistency (README + marketplace, fail-closed) --------
# Assert the expected count-string is PRESENT rather than scanning for any
# number. This ignores unrelated numbers ("install all 4 subset plugins") and
# fails loudly if the marker is reworded or removed — a scan-and-compare check
# silently stops checking when its pattern no longer matches.
readme = read_text(README).lower()
for marker in (f"all {count} specialist", f"all {count} description"):
    if marker not in readme:
        fail(f"README: expected roster marker '{marker}' not found (count {count})")

if marketplace:
    full = next((e for e in marketplace.get("plugins", []) if e.get("name") == "agents"), None)
    if full and f"All {count} specialist" not in full.get("description", ""):
        fail(f"marketplace 'agents' description: expected 'All {count} specialist' not found")

# --- 4. subset groups partition the roster (exclusive + exhaustive) --------
# The full bundle ("agents") lists every agent; the subset groups partition it.
grouped: dict[str, str] = {}
if marketplace:
    for entry in marketplace.get("plugins", []):
        for rel in entry.get("agents", []):
            if not (REPO / rel).exists():
                fail(f"marketplace plugin '{entry.get('name')}': missing agents path {rel}")
        if entry.get("name") == "agents":
            listed = {Path(rel).stem for rel in entry.get("agents", [])}
            if listed != {p.stem for p in agent_files}:
                fail("marketplace 'agents' (full bundle): agents list != files under subagents/")
            continue
        for rel in entry.get("agents", []):
            stem = Path(rel).stem
            if stem in grouped:
                fail(f"agent '{stem}' is in two groups: {grouped[stem]} and {entry.get('name')}")
            else:
                grouped[stem] = entry.get("name")
    orphans = {p.stem for p in agent_files} - set(grouped)
    if orphans:
        fail(f"agents in no subset group: {', '.join(sorted(orphans))}")

# --- 4b. docs bundle-count line matches the roster (fail-closed) -----------
if BEST_PRACTICES.exists() and f"{count}-agent bundle" not in read_text(BEST_PRACTICES):
    fail(f"best-practices: expected '{count}-agent bundle' not found (count {count})")

# --- 5. version sync: CHANGELOG header == marketplace version --------------
cl_match = re.search(r"^## \[(\d+\.\d+\.\d+)\]", read_text(CHANGELOG), re.M)
cl_version = cl_match.group(1) if cl_match else None
mp_version = marketplace.get("version") if marketplace else None
if cl_version and mp_version and cl_version != mp_version:
    fail(f"version drift: CHANGELOG [{cl_version}] != marketplace.json version {mp_version}")

# --- 6. plugin loading: marketplace entries are the only manifest ----------
# All plugins share source "./". Claude Code refuses a strict:false entry that
# sets components when a plugin.json exists, auto-discovers an agents/ folder
# on top of any listed paths, and does not load a hooks file path from an
# entry (hooks/hooks.json is picked up by default instead).
if PLUGIN.exists():
    fail("plugin.json must not exist: it conflicts with the strict:false marketplace entries")
if (REPO / "agents").exists():
    fail("agents/ must not exist: Claude Code would auto-load it into every group plugin")
if marketplace:
    for entry in marketplace.get("plugins", []):
        if entry.get("strict") is not False:
            fail(f"marketplace plugin '{entry.get('name')}': must set \"strict\": false")
        if "hooks" in entry:
            fail(f"marketplace plugin '{entry.get('name')}': drop \"hooks\", hooks/hooks.json loads by default")

# --- 7. hook agent lists match the roster and each agent's tools ----------
# The hooks gate by bare agent name, so a renamed agent or a write tool on a
# "read-only" agent silently escapes them. `memory` adds Read/Write/Edit, so it
# makes an agent write-capable too.
def hook_agents(script: str) -> set[str]:
    m = re.search(r'^case "\$agent" in\n\s*([\w|-]+)\)', read_text(REPO / "hooks" / script), re.M)
    if not m:
        fail(f"hooks/{script}: agent case list not found")
        return set()
    return set(m.group(1).split("|"))


def tool_set(fm: dict[str, str]) -> set[str]:
    return {t.strip() for t in fm.get("tools", "").split(",")}


read_only = hook_agents("deny-write-bash.sh")
write_capable = hook_agents("recommend-verifier.sh")
for name in sorted((read_only | write_capable) - frontmatters.keys()):
    fail(f"hooks: agent '{name}' is not in the roster")
for name in sorted(read_only & frontmatters.keys()):
    fm = frontmatters[name]
    if tool_set(fm) & {"Write", "Edit"} or "memory" in fm:
        fail(f"{name}: in the read-only hook list but has Write/Edit or memory")
for name in sorted(write_capable & frontmatters.keys()):
    if not tool_set(frontmatters[name]) & {"Write", "Edit"}:
        fail(f"{name}: in the verifier hook list but has no Write/Edit")

# --- 8. hook smoke test: namespaced agent types are matched ---------------
# Plugin agents reach hooks as "<plugin>:<name>"; a bare-name match never fires.
def run_hook(script: str, payload: dict) -> str:
    res = subprocess.run([str(REPO / "hooks" / script)], input=json.dumps(payload),
                         capture_output=True, text=True)
    if res.returncode != 0:
        fail(f"hooks/{script}: exit {res.returncode}: {res.stderr.strip()}")
    return res.stdout


if shutil.which("jq"):
    if "deny" not in run_hook("deny-write-bash.sh", {"agent_type": "agents-quality:review",
                                                     "tool_input": {"command": "touch x"}}):
        fail("deny-write-bash.sh: did not block a write from agents-quality:review")
    if run_hook("deny-write-bash.sh", {"agent_type": "agents:review",
                                       "tool_input": {"command": "git diff 2>/dev/null"}}):
        fail("deny-write-bash.sh: blocked a read-only command")
    if "PostToolUse" not in run_hook("recommend-verifier.sh", {"tool_input": {"subagent_type": "agents-ops:backend"}}):
        fail("recommend-verifier.sh: no reminder for agents-ops:backend")
else:
    print("note: jq not found, hook smoke test skipped", file=sys.stderr)

# --- report ----------------------------------------------------------------
if errors:
    print(f"FAIL: {len(errors)} validation error(s):", file=sys.stderr)
    for e in errors:
        print(f"  - {e}", file=sys.stderr)
    sys.exit(1)

print(f"OK: all invariants hold ({count} agents, version {mp_version})")
