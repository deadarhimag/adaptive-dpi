"""Local privacy gate. Report locations, never matched values."""

import argparse
from collections import Counter, defaultdict
from hashlib import sha256
from io import BytesIO
from ipaddress import IPv4Address
import json
from pathlib import Path, PurePosixPath
import re
import subprocess
from xml.etree.ElementTree import ParseError, fromstring
from zipfile import BadZipFile, ZipFile

from evidence_export import (
    PRIVATE, XML_DECLARATION, json_object, load_private_profile, private_local_path, profile_patterns, safe_path,
    verify_export,
)


ROOT = Path(__file__).resolve().parents[1]
LIMIT = 32 * 1024 * 1024
WRAPPER_JAR_PATH = "gradle/wrapper/gradle-wrapper.jar"
# Gradle 8.13 Wrapper JAR, сохранённый в 3a64976d6ce5807bbbc5207f58de66ad49e404eb.
# Перед заменой сверь SHA-256 JAR с https://gradle.org/release-checksums/ и
# представь происхождение, новый pin и проверки worktree, index и range на ревью.
WRAPPER_JAR_SHA256 = "81a82aaea5abcc8ff68b3dfcb58b3c3c429378efd98e7433460610fecd7ae45f"
ARCHIVES = {".zip", ".7z", ".rar", ".tgz", ".gz", ".tar", ".apk", ".apks", ".aab", ".jar", ".xz"}
KEY_FILES = {".jks", ".keystore", ".p12", ".pfx", ".kdbx", ".ppk"}
PUBLIC_MAIL = re.compile(r"(?:[0-9]+\+)?[a-z0-9_-]+@users\.noreply\.github\.com\b", re.I)
TOKEN = re.compile(rb"(?i)\b(?:glpat-[a-z0-9_-]{20,}|xox[baprs]-[a-z0-9-]{18,}|AIza[0-9a-z_-]{35}|sk-(?:proj-)?[0-9a-z_-]{32,})\b")
IDENTIFIER = re.compile(
    r"""(?i)(?:\b(imei|imsi|iccid|android[ _-]?id|bssid|ssid|serial(?:number)?|hostname|computername|username|subscriberid|deviceid)\b)
    ["']?\s*[:=]\s*["']?([a-z0-9][a-z0-9 .:_-]{3,63})""", re.X)
PHONE = re.compile(r"(?i)\b(?:телефон|phone|mobile)\s*[:=]\s*(\+?[0-9][0-9 .()\-]{7,24}[0-9])")
COORDINATES = re.compile(r"(?i)\b(?:координаты|coordinates|location)\s*[:=]\s*-?\d{1,3}\.\d{3,}\s*[,;]\s*-?\d{1,3}\.\d{3,}")
PERSON = re.compile(r"(?i)\b(?:фио|адрес проживания|home address|full name)\s*[:=]\s*[^\W\d_].{3,}")
CONTEXT = re.compile(r"(?i)\b(?:мой (?:телефон|оператор|домашний|город)|моя (?:сеть|сим-карта)|я живу|у меня (?:дома|оператор)|my (?:home network|carrier|phone)|i live in)\b")
LOCAL_PATH = re.compile(
    r"""(?ix)(?<![\w/:.\\])(?:[a-z]:[\\/]+[^\s"'<>|]+
    |\\\\(?:[?.]\\(?:UNC\\)?)?[^\\/\s"'<>|]+[\\/][^\\/\s"'<>|]+
    |/(?:home|Users|root|tmp|var/(?:tmp|folders|lib)|private/(?:tmp|var)|opt|srv
    |workspace|workspaces|Volumes|media|mnt|run/user)/[^\s"'<>|]+
    |file://[a-z0-9/_.-][^\s"'<>|]*)""")
REGION = re.compile(r"""(?i)\b(?:город|район|city|region|carrier|оператор)["']?\s*[:=]\s*["']?([^\W_][\w .-]{2,50})""")
IPV6 = re.compile(r"(?i)(?<![0-9a-f:])(?:f[cd][0-9a-f]{2}|fe[89ab][0-9a-f]):[0-9a-f:]{2,}(?![0-9a-f:])")
MAC = re.compile(r"(?i)(?<![0-9a-f])(?:[0-9a-f]{2}:){5}[0-9a-f]{2}(?![0-9a-f:])")
IP = re.compile(r"(?<![\d.])(?:\d{1,3}\.){3}\d{1,3}(?![\d.])")
PROBE = re.compile(r"(?i)^\s*(?:ssid|bssid|hostname|serial|imei|imsi|iccid|android[_-]?id)\b")
SAFE_IGNORED_FIXTURE_FILES = {
    ".github/scripts/test-diagnostics-on-emulator.sh",
    ".github/scripts/test-vpn-process-recovery.sh",
}
# Emulator/TUN addresses require a matching path and context. Loopback and RFC
# documentation addresses are handled by the address classifier.
SYNTHETIC_ADDRESSES = {str(IPv4Address(bytes(octets))) for octets in ((192, 168, 50, 2), (10, 0, 2, 2))}
# LAB-SOURCE-PRIVACY-REV-001: только alias loopback хоста Android Emulator.
# Привязка пригодна для Git и CRLF checkout. Архив сохраняет исходные байты.
AVD_HOST_ALIAS = str(IPv4Address(bytes((10, 0, 2, 2))))
ANDROID_TEST_AVD_LINES = {
    "app/src/androidTest/java/org/adaptivedpi/android/AppTransportProbe.java":
        ("d5ff3c463cb2157e6d6d6fd39613b577de67c8ca754c2aa45a63b7e3f3287dac", (107, 285)),
    "app/src/androidTest/kotlin/org/adaptivedpi/android/ApplicationTransportInstrumentedTest.kt":
        ("805ef74718e8d0f287971f16ecc80d04074a551c26749b7acfda5de65e94b029", (254, 600)),
}
# Only explicit non-personal values used in the versioned profile example.
REDACTIONS = {"[local_host]", "[local_path]", "[redacted]"}
STANDIN = re.compile(r"(?i)^(?:(?:synthetic|fixture|example|vpn\.tld)[-_ .0-9a-z]*|emulator-\d+)$")
LOCATION_FIELDS = {"coordinates", "location", "координаты"}
LATITUDE_FIELDS = {"lat", "latitude", "широта"}
LONGITUDE_FIELDS = {"lon", "lng", "long", "longitude", "долгота"}
IDENTITY_FIELDS = {"fullname", "фио", "homeaddress", "адреспроживания"}
PHONE_FIELDS = {"phone", "phonenumber", "mobile", "mobilenumber", "телефон", "номертелефона"}
SUBSCRIBER_FIELDS = {"imei", "imsi", "iccid", "subscriberid", "simserialnumber"}
DEVICE_FIELDS = {"ssid", "bssid", "serial", "serialnumber", "adbserial", "deviceserial", "hostname",
                 "computername", "username", "accountname", "deviceid"}
NUMBER = r"[+-]?\d{1,3}(?:\.\d+)?"
COORDINATE_PAIR = re.compile(rf"\s*({NUMBER})\s*[,;]\s*({NUMBER})\s*")
PATH_FIELD = re.compile(r"(?i)(?:path|directory|folder|file|root)s?$")
ABSOLUTE_FIELD_PATH = re.compile(r"/[^\s/]+(?:/[^\r\n/]*)+")


def git(root, *args, data=None):
    return subprocess.run(["git", "--no-optional-locks", "-C", str(root), *args], input=data,
                          stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, check=True).stdout


def decode(raw):
    if raw.startswith((b"\xff\xfe", b"\xfe\xff")):
        return raw.decode("utf-16")
    return raw.decode("utf-8-sig")


def file_id(name, profile):
    try:
        safe_path(name)
    except ValueError:
        unsafe = True
    else:
        unsafe = False
    if unsafe or private_local_path(name) or re.search(r"\b\d{9,}\b", name) or hits(name, name, profile):
        return "path-sha256:" + sha256(name.encode()).hexdigest()[:20]
    return name


def public_license_context(name, text):
    license_file = PurePosixPath(name).name.lower() in {"license", "license.md", "license.txt", "notice", "notice.txt"}
    license_notes = name == "docs/DEPENDENCIES_AND_LICENSES.md"
    return (license_file or license_notes) and re.search(r"(?i)\b(?:copyright|licen[cs]e|лицензия|©)\b", text)


def hits(text, name, profile, *, approved_avd_line=False):
    if any(pattern.search(text) for pattern in profile):
        found = {"local-profile"}
    else:
        found = set()
    raw = text.encode()
    clean = PUBLIC_MAIL.sub("", text)
    emails = re.finditer(PRIVATE["email"], clean.encode())
    if any(not (name.endswith(".kt") and match[0].startswith(b"this@")) for match in emails) and not public_license_context(name, text):
        found.add("email")
    for key in ("home-path", "key", "token", "url-credential"):
        if re.search(PRIVATE[key], raw):
            found.add(key)
    if TOKEN.search(raw):
        found.add("token")
    if LOCAL_PATH.search(text) and "home-path" not in found:
        found.add("absolute-local-path")
    for kind, expression in (("phone", PHONE), ("coordinates", COORDINATES), ("personal-context", CONTEXT), ("personal-identity", PERSON)):
        declaration = {"personal-context": "CONTEXT = ", "regional-profile-context": "REGION = "}.get(kind)
        if expression.search(text) and not (name == "scripts/privacy_scan.py" and declaration and text.startswith(declaration)):
            found.add(kind)
    if ((name != "scripts/privacy_scan.py" or not text.startswith("REGION = "))
            and any(not STANDIN.fullmatch(match[1].strip()) for match in REGION.finditer(text))):
        found.add("regional-profile-context")
    # This fixture compares ULA and link-local handling; exceptions are bound to exact inputs.
    for match in IPV6.finditer(text):
        if (name != "vpn/src/test/kotlin/org/adaptivedpi/android/vpn/diagnostics/ResourceProbeTest.kt"
                or sha256(match[0].lower().encode()).hexdigest() not in ('6d6dc150a1de191714171e5b8fe8736e732163a70d265f0354967c98ed967e10', 'cb2a2b4daa42034943ad79697518ed2ad1b34c4755827a0376b0d25ba754be7f')):
            found.add("private-network-literal")
    if MAC.search(text):
        found.add("mac")
    for m in IDENTIFIER.finditer(text):
        value = m[2].strip()
        label = m[1].lower()
        # Protocol fixture, corroborated by the HEV relay and matching authentication tests.
        if (label == "username" and name == "vpn/src/main/kotlin/org/adaptivedpi/android/vpn/ExperimentalTransport.kt"
                and sha256(value.encode()).hexdigest() == "4bc3f07393f7bc8e0d2b6a40b27695dcff105a082c93683ae5fc07e5af016be7"):
            continue
        if STANDIN.fullmatch(value) or text[m.end(2):].startswith(("$", "{")):
            continue
        if label in {"imei", "imsi", "iccid"} and value.isdigit() and 14 <= len(value) <= 22:
            found.add("subscriber-identifier")
        elif label in {"android id", "android_id", "android-id", "androidid"} and re.fullmatch(r"[0-9a-f]{16}", value, re.I):
            found.add("android-identifier")
        elif label in {"ssid", "serial", "serialnumber", "hostname", "computername", "username", "deviceid"}:
            quoted = text[m.start(2)-1:m.start(2)] in {"\"", "'"}
            field = PROBE.search(text.lstrip('{"\' '))
            if quoted or field:
                found.add("device-or-network-identifier")
    for m in IP.finditer(text):
        try:
            address = IPv4Address(m[0])
        except ValueError:
            continue
        if address.is_loopback or address.is_unspecified or address.is_multicast:
            continue
        if ((name in SAFE_IGNORED_FIXTURE_FILES and m[0] in SYNTHETIC_ADDRESSES)
                or (m[0] == AVD_HOST_ALIAS and (name == "scripts/test-lab/qwen-avd.py" or approved_avd_line))):
            continue
        if (address.packed[0] == 10 or address.packed[:2] == b"\xc0\xa8"
                or address.packed[0] == 172 and 16 <= address.packed[1] <= 31):
            found.add("private-network-literal")
    return found


HIGH = {"local-profile", "private-local-path", "key", "token", "url-credential", "subscriber-identifier", "android-identifier",
        "key-material-file", "untrusted-wrapper-jar"}


def locate(name, line, category, profile):
    return {"file": file_id(name, profile), "line": line, "category": category,
            "risk": "high" if category in HIGH else "review",
            "disposition": "prohibited-pattern"
            if category in {"local-profile", "private-local-path", "key-material-file"} else "requires-context"}


def field_name(key):
    return re.sub(r"[\s_-]+", "", key.rsplit("}", 1)[-1].casefold())


def location_value(value, bound):
    if type(value) in (int, float):
        return abs(value) <= bound
    return isinstance(value, str) and re.fullmatch(NUMBER, value.strip()) and abs(float(value)) <= bound


def coordinates(values):
    return len(values) == 2 and location_value(values[0], 90) and location_value(values[1], 180)


def field_categories(fields, name, profile):
    observed = set()
    latitude = longitude = False
    for key, value in fields:
        label = field_name(key)
        if label in LATITUDE_FIELDS:
            latitude |= bool(location_value(value, 90))
        if label in LONGITUDE_FIELDS:
            longitude |= bool(location_value(value, 180))
        if label in LOCATION_FIELDS and isinstance(value, list) and (
                coordinates(value) or (label == "coordinates" and coordinates(value[::-1]))):
            observed.add("coordinates")
        if not isinstance(value, str) and type(value) is not int:
            continue
        value = str(value).strip()
        observed.update(hits(value, name, profile))
        if not value or value.casefold() in REDACTIONS:
            continue
        if label in LOCATION_FIELDS:
            match = COORDINATE_PAIR.fullmatch(value.strip("[]()"))
            if match and coordinates(match.groups()):
                observed.add("coordinates")
        if label in IDENTITY_FIELDS:
            observed.add("personal-identity")
        elif STANDIN.fullmatch(value):
            continue
        elif label in PHONE_FIELDS and PHONE.fullmatch("phone: " + value):
            observed.add("phone")
        elif label in SUBSCRIBER_FIELDS and re.fullmatch(r"\d{14,22}", value):
            observed.add("subscriber-identifier")
        elif label == "androidid" and re.fullmatch(r"[0-9a-f]{16}", value, re.I):
            observed.add("android-identifier")
        elif label in DEVICE_FIELDS:
            observed.add("device-or-network-identifier")
        if PATH_FIELD.search(label) and ABSOLUTE_FIELD_PATH.fullmatch(value):
            observed.add("absolute-local-path")
    if latitude and longitude:
        observed.add("coordinates")
    return observed


def reject_json_constant(_value):
    raise ValueError("invalid JSON constant")


def json_categories(obj, name, profile):
    observed = hits(obj, name, profile) if isinstance(obj, str) else set()
    pending = [obj]
    while pending:
        node = pending.pop()
        if isinstance(node, list):
            for item in node:
                if isinstance(item, str):
                    observed.update(hits(item, name, profile))
                elif isinstance(item, (list, dict)):
                    pending.append(item)
        elif isinstance(node, dict):
            observed.update(field_categories(node.items(), name, profile))
            for key, value in node.items():
                observed.update(hits(key, name, profile))
                if isinstance(value, (list, dict)):
                    pending.append(value)
    return observed


def xml_categories(root, name, profile):
    observed = set()
    for node in root.iter():
        fields = list(node.attrib.items())
        if isinstance(node.text, str):
            fields.append((node.tag, node.text))
        fields.extend((child.tag, child.text) for child in node if len(child) == 0 and child.text)
        key, value = node.get("name", node.get("key")), node.get("value", node.text)
        if key and value:
            fields.append((key, value))
        observed.update(field_categories(fields, name, profile))
        if node.tail:
            observed.update(hits(node.tail, name, profile))
    return observed


def scan_bytes(name, raw, profile, *, archive_member=False):
    if private_local_path(name):
        return [locate(name, 0, "private-local-path", profile)]
    suffix = PurePosixPath(name).suffix.lower()
    observations = []
    if file_id(name, profile) != name:
        observations.append(locate(name, 0, "sensitive-file-name", profile))
    if suffix in KEY_FILES:
        return observations + [locate(name, 0, "key-material-file", profile)]
    if archive_member and (suffix in ARCHIVES or raw.startswith((b"PK\x03\x04", b"7z\xbc\xaf\x27\x1c", b"Rar!", b"\x1f\x8b"))):
        return observations + [locate(name, 0, "nested-archive", profile)]
    if len(raw) > LIMIT:
        return observations + [locate(name, 0, "oversized", profile)]
    if name == WRAPPER_JAR_PATH:
        if sha256(raw).hexdigest() != WRAPPER_JAR_SHA256:
            observations.append(locate(name, 0, "untrusted-wrapper-jar", profile))
        return observations
    try:
        body = decode(raw)
        if "\x00" in body:
            raise UnicodeError
    except UnicodeError:
        return observations + [locate(name, 0, "opaque-binary", profile)]
    # Archived repository sources retain the same narrowly scoped fixture rules.
    context = name.removeprefix("source/") if archive_member else name
    fixture = ANDROID_TEST_AVD_LINES.get(context)
    approved_lines = ()
    if fixture and sha256(raw.replace(b"\r\n", b"\n")).hexdigest() == fixture[0]:
        approved_lines = fixture[1]
    for number, line in enumerate(body.splitlines(), 1):
        for category in sorted(hits(line, context, profile, approved_avd_line=number in approved_lines)):
            observations.append(locate(name, number, category, profile))
    structured = set()
    if suffix == ".json":
        try:
            obj = json.loads(body, object_pairs_hook=json_object, parse_constant=reject_json_constant)
            structured.update(json_categories(obj, context, profile))
        except (ValueError, RecursionError, UnicodeError):
            structured.add("invalid-json")
    elif suffix == ".xml":
        if XML_DECLARATION.search(body):
            structured.add("unsupported-xml")
        else:
            try:
                root = fromstring(body)
            except (ValueError, ParseError):
                structured.add("invalid-xml")
            else:
                structured.update(xml_categories(root, context, profile))
    for category in sorted(structured - {row["category"] for row in observations}):
        observations.append(locate(name, 0, category, profile))
    return observations


def worktree_names(root):
    return sorted(set(git(root, "ls-files", "-z", "--cached").decode().rstrip("\x00").split("\x00")) - {""})


def scan_worktree(root, profile):
    names = worktree_names(root)
    findings = []
    recognized_binaries = 0
    for name in names:
        path = root / name
        if not path.exists():
            continue  # Staged or pending removal; index is checked independently.
        if path.is_symlink():
            findings.append(locate(name, 0, "unreadable", profile))
            continue
        try:
            raw = path.read_bytes()
        except OSError:
            findings.append(locate(name, 0, "unreadable", profile))
            continue
        result = scan_bytes(name, raw, profile)
        if name == WRAPPER_JAR_PATH and not result:
            recognized_binaries += 1
        findings.extend(result)
    return {"tracked": len(names), "recognizedBinary": recognized_binaries, "findings": findings}


def batch_objects(root, identifiers):
    identifiers = sorted(set(identifiers))
    if not identifiers:
        return {}
    sizes = git(root, "cat-file", "--batch-check", data="".join(x + "\n" for x in identifiers).encode())
    selected = [parts[0] for line in sizes.decode().splitlines() if len(parts := line.split()) == 3 and int(parts[2]) <= LIMIT]
    data = BytesIO(git(root, "cat-file", "--batch", data="".join(x + "\n" for x in selected).encode()))
    result = {}
    for oid in selected:
        head = data.readline().decode().split()
        if len(head) != 3 or head[0] != oid:
            raise ValueError("unexpected Git object")
        result[oid] = data.read(int(head[2]))
        if data.read(1) != b"\n":
            raise ValueError("unexpected Git object boundary")
    return result


def scan_index(root, profile):
    entries = []
    for row in git(root, "ls-files", "--stage", "-z").decode().split("\x00"):
        if row:
            header, name = row.split("\t", 1)
            mode, oid, stage = header.split()
            entries.append((name, mode, oid, stage))
    blobs = batch_objects(root, (oid for _, mode, oid, stage in entries if mode.startswith("100") and stage == "0"))
    findings = []
    for name, mode, oid, stage in entries:
        if stage != "0" or not mode.startswith("100"):
            findings.append(locate(name, 0, "unreadable", profile))
        elif oid not in blobs:
            findings.append(locate(name, 0, "oversized", profile))
        else:
            findings.extend(scan_bytes(name, blobs[oid], profile))
    return {"entries": len(entries), "findings": findings}


def scan_history(root, profile):
    refs = git(root, "for-each-ref", "--format=%(objectname) %(objecttype) %(refname)").decode().splitlines()
    commits = git(root, "rev-list", "--all").decode().splitlines()
    scope = defaultdict(set)
    non_commit_refs = 0
    tag_refs = defaultdict(set)
    for line in refs:
        oid, object_type, ref = line.split(" ", 2)
        if object_type == "tag":
            tag_refs[oid].add(file_id(ref, profile))
        try:
            result = git(root, "rev-list", oid).decode().splitlines()
        except subprocess.CalledProcessError:
            non_commit_refs += 1
            continue
        for commit in result:
            scope[commit].add(file_id(ref, profile))
    trees = {}
    paths = defaultdict(set)
    for commit in commits:
        pairs = []
        for entry in git(root, "ls-tree", "-r", "-z", commit).decode().split("\x00"):
            if entry:
                header, name = entry.split("\t", 1)
                _, obj_type, oid = header.split()
                if obj_type == "blob":
                    pairs.append((name, oid))
                    paths[oid].add(name)
        trees[commit] = pairs
    grouped = defaultdict(list)
    blobs = batch_objects(root, list(paths) + commits)
    for oid in set(paths) - blobs.keys():
        for name in paths[oid]:
            grouped[(name, oid)] = [locate(name, 0, "oversized", profile)]
    for oid, raw in blobs.items():
        if oid in paths:
            for name in paths[oid]:
                grouped[(name, oid)] = scan_bytes(name, raw, profile)
        else:
            metadata, _, message = raw.partition(b"\n\n")
            for number, line in enumerate(decode(metadata).splitlines(), 1):
                for role in ("author", "committer"):
                    if line.startswith(role + " "):
                        grouped[("metadata", oid)].append(locate("git/commit-metadata", number, "git-" + role + "-name", profile))
                        email = re.search(r"<([^<>]+)>", line)
                        if email and not PUBLIC_MAIL.fullmatch(email[1]):
                            grouped[("metadata", oid)].append(locate("git/commit-metadata", number, "git-" + role + "-email", profile))
            for row in scan_bytes("git/commit-message", message, profile):
                grouped[("metadata", oid)].append(row)
    observed = {}
    tags = dict(tag_refs)
    inspected_tags = set()
    tag_target = {}
    while tags:
        tag_objects = batch_objects(root, tags)
        parents = defaultdict(set)
        for oid, addresses in tags.items():
            inspected_tags.add(oid)
            if oid not in tag_objects:
                findings = [locate("git/tag-metadata", 0, "oversized", profile)]
            else:
                raw = tag_objects[oid]
                metadata, _, message = raw.partition(b"\n\n")
                fields = decode(metadata).splitlines()
                findings = scan_bytes("git/tag-message", message, profile)
                for number, line in enumerate(fields, 1):
                    if line.startswith("tagger "):
                        findings.append(locate("git/tag-metadata", number, "git-tagger-name", profile))
                        email = re.search(r"<([^<>]+)>", line)
                        if email and not PUBLIC_MAIL.fullmatch(email[1]):
                            findings.append(locate("git/tag-metadata", number, "git-tagger-email", profile))
                if len(fields) > 1 and fields[1] == "type tag" and fields[0].startswith("object "):
                    parent = fields[0].removeprefix("object ")
                    tag_target[oid] = parent
                    if parent not in inspected_tags:
                        parents[parent].update(addresses)
            for row in findings:
                identity = (row["file"], row["line"], row["category"], oid)
                observed[identity] = {**row, "object": oid, "commits": [], "refs": set()}
        tags = dict(parents)
    # Propagate provenance independently from object deduplication. A tag object
    # can have its own ref and be reachable through other annotated tags.
    tag_scope = defaultdict(set)
    for origin, addresses in tag_refs.items():
        current = origin
        visited = set()
        while current is not None and current not in visited:
            visited.add(current)
            tag_scope[current].update(addresses)
            current = tag_target.get(current)
    for row in observed.values():
        row["refs"].update(tag_scope[row["object"]])
    for commit, pairs in trees.items():
        for name, oid in pairs + [("metadata", commit)]:
            key = (name, oid)
            for row in grouped[key]:
                identity = (row["file"], row["line"], row["category"], oid)
                existing = observed.setdefault(identity, {**row, "object": oid, "commits": [], "refs": set()})
                existing["commits"].append(commit)
                existing["refs"].update(scope[commit])
    for row in observed.values():
        row["refs"] = sorted(row["refs"])
    return {"refCount": len(refs), "commitCount": len(commits), "blobCount": len(paths), "annotatedTagObjects": len(inspected_tags), "nonCommitRefs": non_commit_refs,
            "findings": sorted(observed.values(), key=lambda row: (row["file"], row["line"], row["category"], row["object"]))}


def scan_archive(path, values, profile):
    verify_export(path, private_values=values)
    with ZipFile(path) as archive:
        members = len(archive.infolist())
        findings = [row for member in archive.infolist()
                    for row in scan_bytes(member.filename, archive.read(member), profile, archive_member=True)]
    return {"members": members, "findings": findings}


def scan_candidate(path, profile):
    if path.is_symlink() or not path.is_file() or path.stat().st_size > LIMIT:
        raise ValueError("candidate must be a bounded regular file")
    return {"findings": scan_bytes("candidate/" + path.name, path.read_bytes(), profile, archive_member=True)}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--worktree", action="store_true")
    parser.add_argument("--index", action="store_true")
    parser.add_argument("--history", action="store_true", help="read-only audit; historical findings do not change the gate")
    parser.add_argument("--archive", type=Path)
    parser.add_argument("--candidate", action="append", type=Path, default=[])
    parser.add_argument("--private-profile", type=Path, default=ROOT / ".local/privacy-profile.json")
    parser.add_argument("--require-private-profile", action="store_true", help="reject a missing or empty private profile")
    args = parser.parse_args()
    try:
        values = load_private_profile(args.private_profile, required=args.require_private_profile)
        profile = profile_patterns(values)
        report = {"schemaVersion": 1, "scope": {}}
        scope = report["scope"]
        if args.worktree or not (args.index or args.history or args.archive or args.candidate):
            scope["worktree"] = scan_worktree(ROOT, profile)
        if args.index or not (args.worktree or args.history or args.archive or args.candidate):
            scope["index"] = scan_index(ROOT, profile)
        if args.history:
            scope["history"] = scan_history(ROOT, profile)
        if args.archive:
            scope["archive"] = scan_archive(args.archive, values, profile)
        for number, path in enumerate(args.candidate, 1):
            scope[f"candidate-{number}"] = scan_candidate(path, profile)
        for data in scope.values():
            data["categories"] = dict(sorted(Counter(item["category"] for item in data["findings"]).items()))
        report["passed"] = not any(data["findings"] for name, data in scope.items() if name != "history")
    except (OSError, ValueError, KeyError, TypeError, AttributeError, ParseError, BadZipFile, subprocess.CalledProcessError) as error:
        print(json.dumps({"passed": False, "scanError": type(error).__name__}))
        return 2
    print(json.dumps(report, ensure_ascii=True, indent=2))
    return 0 if report["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
