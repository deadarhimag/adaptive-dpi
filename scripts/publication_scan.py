"""Read-only privacy check of an exact proposed Git publication range."""

import argparse
from collections import defaultdict
import json
import os
from pathlib import Path
import re
import subprocess

from privacy_scan import ROOT, PUBLIC_MAIL, batch_objects, decode, git, locate, profile_patterns, scan_bytes
from evidence_export import json_object, load_private_profile


def resolve(root, value):
    if not re.fullmatch(r"(?:[a-f0-9]{40}|[a-f0-9]{64})", value):
        raise ValueError("expected a full commit SHA")
    commit = git(root, "rev-parse", "--verify", value + "^{commit}").decode().strip()
    if commit != value:
        raise ValueError("expected an exact commit object")
    return commit


def tree_items(root, revision):
    entries = {}
    for entry in git(root, "ls-tree", "-r", "-z", revision).decode().split("\x00"):
        if entry:
            header, name = entry.split("\t", 1)
            mode, kind, object_id = header.split()
            entries[name] = (mode, kind, object_id)
    return entries


def load_approved_identities(path, *, required=False):
    if path is None:
        if required:
            raise ValueError("an approved identity list is required")
        return frozenset()
    entries = json.loads(path.read_bytes(), object_pairs_hook=json_object)
    if not isinstance(entries, list) or not entries:
        raise ValueError("invalid or empty approved identity list")

    def pair(entry):
        if not isinstance(entry, dict) or set(entry) != {"name", "email"}:
            raise ValueError("invalid approved identity")
        name, email = entry["name"], entry["email"]
        if (not isinstance(name, str) or not name.strip() or name.strip() != name
                or re.search(r"[<>\x00-\x1f\x7f]", name)
                or not isinstance(email, str) or not PUBLIC_MAIL.fullmatch(email)):
            raise ValueError("invalid approved identity")
        return name, email

    bindings = set()
    for entry in entries:
        if isinstance(entry, dict) and set(entry) == {"author", "committer"}:
            binding = pair(entry["author"]), pair(entry["committer"])
        else:
            identity = pair(entry)
            binding = identity, identity
        if binding in bindings:
            raise ValueError("duplicate approved identity binding")
        bindings.add(binding)
    return frozenset(bindings)


def metadata_findings(raw, profile, approved_identities):
    header, _, message = raw.partition(b"\n\n")
    findings = scan_bytes("git/commit-message", message, profile)
    identities = {}
    for number, line in enumerate(decode(header).splitlines(), 1):
        match = re.fullmatch(r"(author|committer) (.*) <([^<>]*)> \d+ [+-]\d{4}", line)
        if not match:
            if line.startswith(("author ", "committer ")):
                findings.append(locate("git/commit-metadata", number, "invalid-identity", profile))
            continue
        role, name, email = match.groups()
        if role in identities:
            findings.append(locate("git/commit-metadata", number, "invalid-identity", profile))
        identities[role] = (name, email)
        position = 0 if role == "author" else 1
        if not PUBLIC_MAIL.fullmatch(email) or not any(
                binding[position] == (name, email) for binding in approved_identities):
            findings.append(locate("git/commit-metadata", number, f"git-{role}-identity", profile))
        for item in scan_bytes("git/commit-metadata", f"{name} <{email}>".encode(), profile):
            findings.append({**item, "line": number})
    if identities.keys() != {"author", "committer"}:
        findings.append(locate("git/commit-metadata", 0, "invalid-identity", profile))
    elif (identities["author"], identities["committer"]) not in approved_identities:
        findings.append(locate("git/commit-metadata", 0, "git-identity-binding", profile))
    return findings


def scan_publication_range(root, base, head, profile=(), approved_identities=()):
    if git(root, "rev-parse", "--is-shallow-repository").strip() != b"false":
        raise ValueError("shallow repository cannot qualify history")
    if git(root, "replace", "-l").strip():
        raise ValueError("replace refs cannot qualify original Git objects")
    graft_file = root / git(root, "rev-parse", "--git-path", "info/grafts").decode().strip()
    if "GIT_GRAFT_FILE" in os.environ or graft_file.exists() or graft_file.is_symlink():
        raise ValueError("grafts cannot qualify original Git parentage")
    config = subprocess.run(["git", "-C", str(root), "config", "--get-regexp",
                             r"^extensions\.partialclone$|^remote\..*\.promisor$"],
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False)
    if config.returncode != 1:
        raise ValueError("cannot verify a complete local repository")
    head = resolve(root, head)
    if base is None:
        baseline = {}
        revision_range = head
    else:
        base = resolve(root, base)
        if git(root, "merge-base", base, head).decode().strip() != base:
            raise ValueError("base must be an ancestor of the proposed tip")
        baseline = tree_items(root, base)
        revision_range = base + ".." + head
    revisions = git(root, "rev-list", "--reverse", revision_range).decode().splitlines()
    files = defaultdict(list)
    for revision in revisions:
        for name, entry in tree_items(root, revision).items():
            files[(name, *entry)].append(revision)
    # Also scan the tip when the range is empty. It cannot prove an unreviewed tip clean.
    if not revisions:
        for name, entry in baseline.items():
            files[(name, *entry)].append(head)
    objects = batch_objects(root, set(revisions) | {oid for _, _, kind, oid in files if kind == "blob"})
    rows = []
    for (name, mode, kind, oid), seen in sorted(files.items()):
        if kind != "blob" or mode not in {"100644", "100755"}:
            found = [locate(name, 0, "uninspected-tree-entry", profile)]
        elif oid not in objects:
            found = [locate(name, 0, "unreadable", profile)]
        else:
            found = scan_bytes(name, objects[oid], profile)
        # Inherited material in an intermediate tree remains reviewable. It is
        # blocking at the tip or if its path/blob pairing differs from the baseline.
        inherited = baseline.get(name) == (mode, kind, oid)
        rows.extend({**item, "object": oid, "commits": seen, "origin": "base" if inherited else "range",
                     "blocking": not inherited or head in seen} for item in found)
    for revision in revisions:
        raw = objects.get(revision)
        found = (metadata_findings(raw, profile, approved_identities) if raw is not None
                 else [locate("git/commit-metadata", 0, "unreadable", profile)])
        rows.extend({**item, "object": revision, "commits": [revision], "origin": "metadata", "blocking": True}
                    for item in found)
    return {"schemaVersion": 1, "base": base, "head": head, "commitCount": len(revisions),
            "pathObjects": len(files), "passed": not any(item["blocking"] for item in rows), "findings": rows}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    history = parser.add_mutually_exclusive_group(required=True)
    history.add_argument("--base")
    history.add_argument("--full-history", action="store_true", help="scan the tip and every ancestor, including roots")
    parser.add_argument("--head", required=True)
    parser.add_argument("--private-profile", type=Path, default=ROOT / ".local/privacy-profile.json")
    parser.add_argument("--require-private-profile", action="store_true", help="reject a missing or empty private profile")
    parser.add_argument("--approved-identities", type=Path, help="local JSON array of exact public identity bindings")
    parser.add_argument("--require-approved-identities", action="store_true", help="reject a missing identity list")
    args = parser.parse_args()
    try:
        values = load_private_profile(args.private_profile, required=args.require_private_profile)
        identities = load_approved_identities(args.approved_identities, required=args.require_approved_identities)
        report = scan_publication_range(ROOT, args.base, args.head, profile_patterns(values), identities)
    except (OSError, UnicodeError, ValueError, subprocess.CalledProcessError) as error:
        print(json.dumps({"passed": False, "scanError": type(error).__name__}))
        return 2
    print(json.dumps(report, ensure_ascii=True, indent=2))
    return 0 if report["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
