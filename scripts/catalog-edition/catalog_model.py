"""Узкий офлайн-переход от принятого исходника к четвёрке DomainRule и её паспортам."""
from dataclasses import asdict, dataclass
import argparse
import hashlib
import json
from pathlib import Path
import subprocess
import sys


SOURCE_COMMIT = "1ab59021b5eb111e8ea9deac81345eb85d58d0c9"
LOCAL_SOURCE_COMMIT = "c9757d714cfab910350a2a82f35f5e77cc3fd1e4"
SOURCE_TREE = "53a6fe113f1cd6aa05b39165b07089b9229f553e"
SOURCE_JSON_PATH = "domain-blocklists/catalog/ads-v1.json"
SOURCE_TSV_PATH = "domain-blocklists/lists/ads-v1.tsv"
SOURCE_JSON_SHA256 = "c54835034cc5fc443aff15510db5d9e7bb6f110c7b9a5cdcb6ee739b712a874b"
RULES_SHA256 = "068668707f137f3b1d3332edc5cda50932e65169cb6ecf622375d44a786528d6"
COLUMNS = ("domain", "scope", "action", "category")
LONG_MAX = 2**63 - 1


class Rejected(ValueError):
    pass


@dataclass(frozen=True)
class Source:
    kind: str
    revision: str
    tree: str | None
    jsonSha256: str
    rulesSha256: str


@dataclass(frozen=True)
class Rule:
    domain: str
    scope: str
    action: str
    category: str


@dataclass(frozen=True)
class Evidence:
    url: str
    locator: str
    lastUpdated: str | None


@dataclass(frozen=True)
class SourceNotice:
    id: str
    url: str
    documentationLicense: str | None
    scope: str


@dataclass(frozen=True)
class RowLink:
    row: int
    rowSha256: str
    sourcePolicyIds: tuple[str, ...]
    evidence: tuple[Evidence, ...]


@dataclass(frozen=True)
class Edition:
    catalogVersion: int
    source: Source
    edition: str
    checkedOn: str
    rules: tuple[Rule, ...]
    notices: tuple[SourceNotice, ...]
    rowLinks: tuple[RowLink, ...]

    def filter_input(self):
        # Аргументы версии и правил для отдельного Kotlin-вызова.
        return {"catalogVersion": self.catalogVersion, "rules": [asdict(rule) for rule in self.rules]}


@dataclass(frozen=True)
class State:
    high_water: int = 0
    active: Edition | None = None
    previous: Edition | None = None


def require(condition, message):
    if not condition:
        raise Rejected(message)


def sha(data):
    return hashlib.sha256(data).hexdigest()


def unique_object(pairs):
    obj = dict(pairs)
    require(len(obj) == len(pairs), "повторяющееся JSON-поле")
    return obj


def text(value):
    return isinstance(value, str) and bool(value.strip())


def optional_text(value):
    return value is None or text(value)


def prepare_local_edition(source_json, rules_tsv, source):
    require(sha(source_json) == source.jsonSha256, "не совпадает хеш исходной редакции")
    require(sha(rules_tsv) == source.rulesSha256 == RULES_SHA256, "не совпадают четыре утверждённых exact правила")
    record = json.loads(source_json, object_pairs_hook=unique_object)
    require(isinstance(record, dict) and type(record.get("schemaVersion")) is int and record["schemaVersion"] == 1,
            "неподдерживаемая схема редакции")
    version = record.get("catalogVersion")
    require(type(version) is int and 0 < version <= LONG_MAX, "неверная версия каталога")
    require(text(record.get("edition")) and text(record.get("checkedOn")), "неполный паспорт редакции")

    policies = record.get("sourcePolicies")
    require(isinstance(policies, dict) and policies, "нет паспортов источников")
    notices = []
    for policy_id, policy in sorted(policies.items()):
        require(text(policy_id) and isinstance(policy, dict) and text(policy.get("url"))
                and text(policy.get("scope")) and "documentationLicense" in policy
                and optional_text(policy["documentationLicense"]), "неполный паспорт источника")
        notices.append(SourceNotice(policy_id, policy["url"], policy["documentationLicense"], policy["scope"]))

    entries = record.get("entries")
    require(isinstance(entries, list) and len(entries) == 4, "ожидаются четыре записи")
    projected, rules, links = [], [], []
    for row, entry in enumerate(entries, 1):
        require(isinstance(entry, dict) and text(entry.get("domain"))
                and [entry.get(key) for key in COLUMNS[1:]] == ["exact", "block", "ads"],
                "неверный состав точного правила")
        require(entry["domain"].isascii(), "не-ASCII имя в принятой выборке")
        raw = ("\t".join(entry[key] for key in COLUMNS) + "\n").encode("ascii")
        projected.append(raw)
        ids, items = entry.get("sourcePolicyIds"), entry.get("evidence")
        require(isinstance(ids, list) and ids and all(text(key) and key in policies for key in ids)
                and len(set(ids)) == len(ids), "правило ссылается на неизвестный или повторный паспорт")
        require(isinstance(items, list) and items, "нет свидетельств правила")
        sources = []
        for item in items:
            require(isinstance(item, dict) and text(item.get("url")) and text(item.get("locator"))
                    and "lastUpdated" in item and optional_text(item["lastUpdated"]), "неполное свидетельство правила")
            sources.append(Evidence(item["url"], item["locator"], item["lastUpdated"]))
        links.append(RowLink(row, sha(raw), tuple(ids), tuple(sources)))
        rules.append(Rule(entry["domain"], "EXACT", "BLOCK", "ADS"))

    require(b"".join(projected) == rules_tsv, "правила редакции расходятся с закреплённым TSV")
    return Edition(version, source, record["edition"], record["checkedOn"], tuple(rules), tuple(notices), tuple(links))


def git(repo, *args):
    command = ["git", "--no-lazy-fetch", "--no-optional-locks", "-C", str(repo), *args]
    result = subprocess.run(command, capture_output=True)
    require(result.returncode == 0, result.stderr.decode(errors="replace").strip())
    return result.stdout


def prepare_git_edition(repo, revision=SOURCE_COMMIT):
    # Объекты читаются напрямую. Состояние рабочей копии не влияет на привязку.
    require(revision in (SOURCE_COMMIT, LOCAL_SOURCE_COMMIT), "другая закреплённая исходная ревизия")
    tree = git(repo, "rev-parse", "--verify", f"{revision}^{{tree}}").decode().strip()
    require(tree == SOURCE_TREE, "другое дерево исходной редакции")
    source_json = git(repo, "show", f"{tree}:{SOURCE_JSON_PATH}")
    rules_tsv = git(repo, "show", f"{tree}:{SOURCE_TSV_PATH}")
    source = Source("approved-source-edition", SOURCE_COMMIT, tree, SOURCE_JSON_SHA256, RULES_SHA256)
    return prepare_local_edition(source_json, rules_tsv, source)


def activate(state, prepared):
    require(prepared.catalogVersion > state.high_water, "версия не выше high-water")
    return State(prepared.catalogVersion, prepared, state.active)


def restore_previous(state):
    require(state.previous is not None, "нет предыдущей принятой редакции")
    return State(state.high_water, state.previous, state.active)


def wire_edition(edition):
    result = {"scope": "offline_source_edition", "filterInput": edition.filter_input(),
              "source": asdict(edition.source), "edition": edition.edition, "checkedOn": edition.checkedOn,
              "notices": [asdict(notice) for notice in edition.notices],
              "rowLinks": [asdict(link) for link in edition.rowLinks]}
    return (json.dumps(result, indent=2, ensure_ascii=False) + "\n").encode("utf-8")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source-repo", type=Path, required=True)
    parser.add_argument("--source-ref", default=SOURCE_COMMIT)
    args = parser.parse_args()
    edition = prepare_git_edition(args.source_repo, args.source_ref)
    sys.stdout.buffer.write(wire_edition(edition))


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError) as error:
        raise SystemExit(f"Редакция отклонена: {error}") from None
