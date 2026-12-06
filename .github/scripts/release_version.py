"""The version of the platform release to cut (workflow release).

Usage: release_version.py [VERSION]
  empty VERSION: the next for this month, YYYY.M.N from today (UTC), N one
                 above the month's highest platform-YYYY.M.N tag, else 1;
  VERSION:       YYYY.M.N, not taken, above the latest release.
Refuses when HEAD already carries a platform tag (nothing new to release).
Prints the version; on refusal prints ::error:: and exits 1, before anything
is created. TODAY=YYYY.M overrides the date (tests only).
"""
import datetime
import os
import re
import subprocess
import sys

FORM = re.compile(r"^[0-9]{4}\.(1[0-2]|[1-9])\.[1-9][0-9]*$")


def fail(message):
    print(f"::error::{message}")
    sys.exit(1)


def key(version):
    return tuple(int(x) for x in version.split("."))


def git(*args):
    return subprocess.run(["git", *args], check=True, capture_output=True, text=True).stdout.split()


versions = sorted(
    (t[len("platform-"):] for t in git("tag", "--list", "platform-*")
     if FORM.match(t[len("platform-"):])),
    key=key)
latest = versions[-1] if versions else None

on_head = git("tag", "--points-at", "HEAD", "--list", "platform-*")
if on_head:
    fail(f"main's head is already released as {', '.join(on_head)}: nothing new to release")

wanted = (sys.argv[1] if len(sys.argv) > 1 else "").strip()
if wanted:
    if not FORM.match(wanted):
        fail(f"{wanted!r} is not YYYY.M.N (month without a leading zero, e.g. 2026.12.2)")
    if wanted in versions:
        fail(f"platform-{wanted} exists already")
    if latest and key(wanted) <= key(latest):
        fail(f"{wanted} is not above the latest release, {latest}")
    print(wanted)
else:
    today = os.environ.get("TODAY") or datetime.datetime.now(datetime.timezone.utc).strftime("%Y.%-m")
    month = [key(v)[2] for v in versions if v.rsplit(".", 1)[0] == today]
    version = f"{today}.{max(month) + 1 if month else 1}"
    if latest and key(version) <= key(latest):
        fail(f"next for {today} would be {version}, not above the latest release, {latest}: type a version")
    print(version)
