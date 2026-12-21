#!/usr/bin/env python3
"""Copy each release's update notes from its appcast-mac.xml into the GitHub Release body.

The update notes users see in the app live in the <description> of the release's own
appcast-mac.xml asset. This script makes the GitHub Release page show the same text.

Body layout it writes:

    <first line of the existing body, e.g. "OnePane 0.2.24 (build ...), commit abc1234">

    <notes converted to Markdown>

Sources, in order:
  1. notes/<version>.md in this repository (for versions whose appcast has no notes)
  2. the <description> for <version> in that release's appcast-mac.xml

Usage:
  sync_release_notes.py [--repo owner/name] [--apply] [--force] [TAG ...]
  (no TAG = every release)

Without --apply it only prints what it would write. A release whose body already has
notes is left alone unless --force is given. Exits 1 if any release has no notes from
either source (or a lookup fails), so CI can flag it; a missing commit only warns.
Needs the gh CLI, signed in (GH_TOKEN in Actions).
"""
import argparse
import html
import json
import os
import re
import subprocess
import sys
import xml.etree.ElementTree as ET

SPARKLE = "{http://www.andymatuschak.org/xml-namespaces/sparkle}"
NOTES_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "notes")


class GhError(Exception):
    pass


def gh(*args, raw=False, stdin=None):
    out = subprocess.run(["gh", "api", *args], capture_output=True, input=stdin)
    if out.returncode:
        raise GhError(f"gh api {' '.join(args)} failed: {out.stderr.decode().strip()}")
    return out.stdout if raw else json.loads(out.stdout or b"null")


def releases(repo, tags):
    if tags:
        return [gh(f"repos/{repo}/releases/tags/{t}") for t in tags]
    out, page = [], 1
    while True:
        batch = gh(f"repos/{repo}/releases?per_page=100&page={page}")
        out += batch
        if len(batch) < 100:
            return out
        page += 1


def appcast_description(repo, release, version):
    asset = next((a for a in release["assets"] if a["name"] == "appcast-mac.xml"), None)
    if not asset:
        return None
    data = gh("-H", "Accept: application/octet-stream",
              f"repos/{repo}/releases/assets/{asset['id']}", raw=True)
    for item in ET.fromstring(data).iter("item"):
        if item.findtext(f"{SPARKLE}shortVersionString") == version:
            d = (item.findtext("description") or "").strip()
            return d or None
    return None


def html_to_markdown(text, version):
    t = text.strip()
    # A lone heading that only repeats the version ("<h2>一窗 0.2.23</h2>") adds nothing on the page.
    headings = re.findall(r"<h[1-6]>(.*?)</h[1-6]>", t, re.S)
    if len(headings) == 1 and version in headings[0]:
        t = re.sub(r"^\s*<h[1-6]>.*?</h[1-6]>\s*", "", t, flags=re.S)
    t = re.sub(r"<h[1-6]>(.*?)</h[1-6]>", lambda m: f"\n### {m.group(1).strip()}\n", t, flags=re.S)
    t = re.sub(r"<li>(.*?)</li>", lambda m: "- " + " ".join(m.group(1).split()), t, flags=re.S)
    t = re.sub(r"<p>(.*?)</p>", lambda m: "\n" + " ".join(m.group(1).split()) + "\n", t, flags=re.S)
    t = re.sub(r"</?ul>", "\n", t)
    t = html.unescape(t)
    t = re.sub(r"\n{3,}", "\n\n", t)
    return t.strip()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--repo", default=os.environ.get("GITHUB_REPOSITORY", "brightac/onepane-releases"))
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--force", action="store_true")
    ap.add_argument("tags", nargs="*")
    a = ap.parse_args()

    errors, warnings = [], []
    try:
        rels = releases(a.repo, a.tags)
    except GhError as e:
        sys.exit(str(e))
    for rel in rels:
        tag = rel["tag_name"]
        try:
            sync_one(a, rel, tag, errors, warnings)
        except (GhError, ET.ParseError) as e:
            errors.append(f"{tag}: {e}")

    in_ci = os.environ.get("GITHUB_ACTIONS")
    for kind, items in (("error", errors), ("warning", warnings)):
        for p in items:
            print(f"::{kind}::{p}" if in_ci else f"{kind.upper()}: {p}", file=sys.stderr)
    # Only missing notes and failures fail the run; a missing commit is just a warning.
    return 1 if errors else 0


def sync_one(a, rel, tag, errors, warnings):
    version = tag.lstrip("v")
    body = (rel.get("body") or "").replace("\r\n", "\n").strip()
    header, _, rest = body.partition("\n")
    header = header.strip() or f"OnePane {version}"
    if "commit" not in header:
        warnings.append(f"{tag}: first line has no commit")
    if rest.strip() and not a.force:
        print(f"== {tag}: body already has notes, skipped (use --force to replace)")
        return

    override = os.path.join(NOTES_DIR, f"{version}.md")
    if os.path.exists(override):
        with open(override, encoding="utf-8") as f:
            notes = f.read().strip()
    else:
        desc = appcast_description(a.repo, rel, version)
        notes = html_to_markdown(desc, version) if desc else None
    if not notes:
        errors.append(f"{tag}: no notes in appcast-mac.xml and no notes/{version}.md")
        return

    new_body = f"{header}\n\n{notes}\n"
    if new_body.strip() == body:
        print(f"== {tag}: up to date")
        return
    print(f"== {tag}: {'updating' if a.apply else 'would write'}\n{new_body}")
    if a.apply:
        gh("-X", "PATCH", f"repos/{a.repo}/releases/{rel['id']}", "--input", "-",
           stdin=json.dumps({"body": new_body}).encode())


if __name__ == "__main__":
    sys.exit(main())
