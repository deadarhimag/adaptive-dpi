"""Verify sanitized diagnostic exports independently of locally retained originals."""

import argparse
from hashlib import sha256
import json
from pathlib import Path, PurePosixPath
import re
from stat import S_IFMT, S_IFREG
from struct import Struct
from unicodedata import normalize
from xml.etree import ElementTree
from zipfile import BadZipFile, ZipFile

from test_runner import lint_report_content


LIMIT = 32 * 1024 * 1024
TOTAL_LIMIT = 256 * 1024 * 1024
PRIVATE = {
    "home-path": rb"(?i)(?:[a-z]:[\\/]+(?:users|documents and settings)[\\/]+[^/\\\s<>\x22]+|/(?:home|Users)/[^/\s<>\x22]+)",
    "key": rb"-----BEGIN (?:[A-Z ]+ )?PRIVATE KEY-----",
    "token": rb"(?i)\b(?:gh[pousr]_[a-z0-9]{25,}|github_pat_[a-z0-9_]{24,}|AKIA[A-Z0-9]{16})\b",
    "url-credential": rb"https?://[^/\s:@]+:[^/\s@]+@",
    "email": rb"(?i)\b[A-Z0-9._%+-]+@[A-Z0-9.-]+\.[A-Z]{2,}\b",
}
HOST = re.compile(rb"(\bhostname\s*=\s*)(['\"])(.*?)\2", re.DOTALL)
LOCAL_HOME = re.compile(PRIVATE["home-path"])
TRANSFORM_LIMIT = "Provenance and fields removed during redaction require the local original."
LOCAL_HEADER = Struct("<4s5H3I2H")
END_RECORD = Struct("<4s4H2IH")
RESERVED_PATH_PART = re.compile(r"(?i)(?:CON|PRN|AUX|NUL|COM[1-9¹²³]|LPT[1-9¹²³]|CONIN\$|CONOUT\$)(?:\.|$)")
XML_DECLARATION = re.compile(r"(?i)<!\s*(?:DOCTYPE|ENTITY)\b")


def digest(data):
    return sha256(data).hexdigest()


def identity(data):
    return {"size": len(data), "sha256": digest(data)}


def safe_path(name):
    if not isinstance(name, str):
        raise ValueError("unsafe archive path")
    path = PurePosixPath(name)
    if (not name or re.search(r'[\\:<>"|?*\x00-\x1f\x7f]', name) or path.is_absolute()
            or path.as_posix() != name or name == "." or any(
                part.endswith((".", " ")) or RESERVED_PATH_PART.match(part) for part in path.parts)):
        raise ValueError("unsafe archive path")
    return name


def private_local_path(name):
    return ".local" in PurePosixPath(name.replace("\\", "/")).as_posix().casefold().split("/")


def load_private_profile(path, *, required=False):
    if not required and not path.exists():
        return []
    values = json.loads(path.read_bytes())
    if required and not values:
        raise ValueError("the required private profile is empty")
    return values


def profile_patterns(values):
    if not isinstance(values, (list, tuple, set)) or any(
            not isinstance(value, str) or len(value.strip()) < 3 for value in values):
        raise ValueError("invalid private profile")
    patterns = []
    for value in sorted(set(values), key=len, reverse=True):
        patterns.append(re.compile(re.escape(value), re.IGNORECASE))
    return patterns


def findings(data, profile):
    groups = sorted(name for name, pattern in PRIVATE.items() if re.search(pattern, data))
    if any(pattern.search(data.decode("utf-8")) for pattern in profile):
        groups.append("profile")
    return groups


def parse_xml(text):
    if XML_DECLARATION.search(text):
        raise ValueError("unsupported XML declarations")
    return ElementTree.fromstring(text)


def lint_criterion(data):
    result = lint_report_content(parse_xml(data.decode("utf-8")))
    if not result["formatValid"]:
        raise ValueError("invalid lint XML")
    return result


def technical_check(data, kind):
    if kind == "lint":
        return lint_criterion(data)
    if kind == "junit-xml":
        root = parse_xml(data.decode("utf-8"))
        if root.tag not in ("testsuite", "testsuites"):
            raise ValueError("invalid JUnit XML")
        cases = [[entry.get("classname"), entry.get("name"),
                  sorted(child.tag for child in entry if child.tag in {"failure", "error", "skipped"})]
                 for entry in root.iter("testcase")]
        if not cases or any(not name or not owner for owner, name, _ in cases):
            raise ValueError("invalid testcase identity")
        return {"cases": cases}
    if kind != "integrity":
        raise ValueError("unknown export check")
    return None


def redact_member(name, original, profile):
    source = original.decode("utf-8")
    for pattern in profile:
        source = pattern.sub("[REDACTED]", source)
    data = LOCAL_HOME.sub(b"[LOCAL_PATH]", source.encode("utf-8"))
    if name.endswith(".xml"):
        data = HOST.sub(rb"\1\2[LOCAL_HOST]\2", data)
    return data


def export_member(name, original, profile, *, origin, check="integrity", revision=None):
    safe_path(name)
    if private_local_path(name) or private_local_path(safe_path(origin)):
        raise ValueError("private local paths cannot be exported")
    data = redact_member(name, original, profile)
    before = technical_check(original, check)
    if technical_check(data, check) != before:
        raise ValueError("redaction alters the technical criterion")
    changed = data != original
    record = {"path": name, **identity(data), "origin": safe_path(origin), "revision": revision, "check": check,
              "relation": "redacted" if changed else "identical", "original": identity(original),
              "limitation": TRANSFORM_LIMIT if changed else None}
    if changed and digest(original) in name:
        record["path"] = name.replace(digest(original), digest(data))
    return record, data


def json_object(pairs):
    record = dict(pairs)
    if len(record) != len(pairs):
        raise ValueError("duplicate manifest field")
    return record


def valid_identity(value):
    return (isinstance(value, dict) and type(value.get("size")) is int and 0 <= value["size"] <= LIMIT
            and isinstance(value.get("sha256"), str) and re.fullmatch("[0-9a-f]{64}", value["sha256"]))


def read_member(archive, member, profile):
    data = archive.read(member)
    data.decode("utf-8", errors="strict")
    categories = findings(member.filename.encode() + b"\n" + data, profile)
    if member.filename.endswith(".xml") and any(match[3] != b"[LOCAL_HOST]" for match in HOST.finditer(data)):
        categories.append("xml-hostname")
    if categories:
        raise ValueError("archive privacy scan detected " + ", ".join(categories))
    return data


def verify_container(archive, members):
    """Accept the single-disk, seekable ZIP layout written by the diagnostic exporter."""
    stream = archive.fp
    offset, directory_size = 0, 0
    for member in sorted(members, key=lambda entry: entry.header_offset):
        if member.header_offset != offset or member.extra or member.comment:
            raise ValueError("unexpected ZIP container metadata")
        stream.seek(offset)
        header = stream.read(LOCAL_HEADER.size)
        if len(header) != LOCAL_HEADER.size:
            raise ValueError("truncated ZIP header")
        magic, _, flags, _, _, _, crc, compressed, size, name_length, extra_length = LOCAL_HEADER.unpack(header)
        encoding = "utf-8" if member.flag_bits & 0x800 else "cp437"
        name = member.filename.encode(encoding)
        if (magic != b"PK\x03\x04" or flags & 8 or extra_length or name_length != len(name)
                or stream.read(name_length) != name
                or (crc, compressed, size) != (member.CRC, member.compress_size, member.file_size)):
            raise ValueError("unexpected ZIP local header")
        offset += LOCAL_HEADER.size + name_length + compressed
        directory_size += 46 + name_length
    stream.seek(offset + directory_size)
    end = stream.read(END_RECORD.size + 1)
    if (archive.comment or len(end) != END_RECORD.size
            or END_RECORD.unpack(end) != (b"PK\x05\x06", 0, 0, len(members), len(members), directory_size, offset, 0)):
        raise ValueError("unexpected ZIP trailer or directory")


def verify_export(path, *, private_values=(), originals=None):
    profile = profile_patterns(private_values)
    with ZipFile(path) as archive:
        members = archive.infolist()
        names = {safe_path(member.filename): member for member in members}
        portable_names = {normalize("NFC", name.casefold()) for name in names}
        if (len(portable_names) != len(members) or "manifest.json" not in names or any(
                member.is_dir() or member.file_size > LIMIT or private_local_path(member.filename)
                or (member.create_system == 3 and S_IFMT(member.external_attr >> 16) not in (0, S_IFREG))
                for member in members)
                or sum(member.file_size for member in members) > TOTAL_LIMIT):
            raise ValueError("invalid archive member set or size")
        verify_container(archive, members)
        manifest = json.loads(read_member(archive, names.pop("manifest.json"), profile), object_pairs_hook=json_object)
        if manifest.get("schemaVersion") != 2 or not isinstance(manifest.get("files"), list):
            raise ValueError("unsupported export manifest")
        records = {safe_path(item["path"]): item for item in manifest["files"]}
        if len(records) != len(manifest["files"]) or set(records) != set(names):
            raise ValueError("manifest does not describe the exact archive")
        summary = {"members": len(records) + 1, "redacted": 0, "technicalChecks": 0,
                   "originalsVerified": 0, "originalsUnavailable": 0, "lint": []}
        for name, record in records.items():
            data = read_member(archive, names[name], profile)
            if not valid_identity(record) or identity(data) != {k: record[k] for k in ("sha256", "size")}:
                raise ValueError("export hash or size mismatch")
            origin = safe_path(record["origin"])
            if private_local_path(origin):
                raise ValueError("private local paths cannot be exported")
            original_identity = record["original"]
            if not valid_identity(original_identity):
                raise ValueError("invalid original identity")
            changed = identity(data) != original_identity
            if (record["relation"] != ("redacted" if changed else "identical")
                    or record["limitation"] != (TRANSFORM_LIMIT if changed else None)
                    or changed and original_identity["sha256"] in name):
                raise ValueError("invalid original/export relationship")
            facts = technical_check(data, record["check"])
            if facts is not None:
                summary["technicalChecks"] += 1
            if record["check"] == "lint":
                summary["lint"].append(facts)
            summary["redacted"] += changed
            if originals is not None and origin in originals:
                original = originals[origin].read_bytes()
                if (identity(original) != original_identity or technical_check(original, record["check"]) != facts
                        or redact_member(name, original, profile) != data):
                    raise ValueError("local original does not match export provenance")
                summary["originalsVerified"] += 1
            else:
                summary["originalsUnavailable"] += 1
    return summary


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path)
    parser.add_argument("--private-profile", type=Path, help="local JSON array of values to scan for")
    args = parser.parse_args()
    try:
        profile = json.loads(args.private_profile.read_bytes()) if args.private_profile else ()
        result = verify_export(args.archive, private_values=profile)
    except (OSError, ValueError, KeyError, TypeError, AttributeError, ElementTree.ParseError, BadZipFile):
        parser.exit(1, "Evidence export failed integrity, semantic or privacy verification.\n")
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
