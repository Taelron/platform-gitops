"""The notes of a platform GitHub Release (workflow release).

Usage: release_notes.py VERSION [PREVIOUS_VERSION]
"Platform release VERSION.", what changed in platform/release.yaml since
PREVIOUS_VERSION (its file at tag platform-PREVIOUS_VERSION; for the first
release, 2026.12.1, platform/releases/2026.12.1.yaml), then the file.
"""
import subprocess
import sys

import yaml


def flat(d, prefix=""):
    out = {}
    for k, v in (d or {}).items():
        name = f"{prefix}{k}"
        if isinstance(v, dict):
            out.update(flat(v, name + "."))
        else:
            out[name] = v
    return out


def at_tag(version):
    for path in ("platform/release.yaml", f"platform/releases/{version}.yaml"):
        r = subprocess.run(["git", "show", f"platform-{version}:{path}"], capture_output=True, text=True)
        if r.returncode == 0:
            return r.stdout
    return None


version = sys.argv[1]
previous = sys.argv[2] if len(sys.argv) > 2 and sys.argv[2] else None
text = open("platform/release.yaml").read()
lines = [f"Platform release {version}.", ""]
if previous:
    before_text = at_tag(previous)
    if before_text is None:
        lines += [f"(No release file found at platform-{previous}.)", ""]
    else:
        before, now = flat(yaml.safe_load(before_text)), flat(yaml.safe_load(text))
        changes = [f"- `{k}`: {before.get(k, '(none)')} → {now.get(k, '(removed)')}"
                   for k in sorted(set(before) | set(now))
                   if k != "release" and before.get(k) != now.get(k)]
        lines += [f"Changed since {previous}:", ""] + (changes or ["- nothing"]) + [""]
lines += ["`platform/release.yaml`:", "", "```yaml", text.rstrip(), "```"]
print("\n".join(lines))
