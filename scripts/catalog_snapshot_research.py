"""Isolated lifecycle model for a prepared catalog and its readers."""

from dataclasses import dataclass, replace
from collections.abc import Mapping
from threading import Lock
from types import MappingProxyType

from catalog_update_research import CatalogError, canonical_synthetic_name, check_cancelled
from domain_research import Decision, Policy, Rule, SuffixIndex, normalize


@dataclass(frozen=True)
class PreparedIndex:
    by_name: Mapping[tuple[str, ...], tuple[Rule, ...]]
    policy: Policy

    matches = SuffixIndex.matches
    lookup = SuffixIndex.lookup


def prepare_index(rules):
    policy = Policy(apps=MappingProxyType({}))
    work = SuffixIndex(rules, policy)
    return PreparedIndex(MappingProxyType({name: tuple(matches) for name, matches in work.by_name.items()}), policy)


@dataclass(frozen=True)
class CatalogView:
    version: int | None
    _index: PreparedIndex
    exceptions: frozenset[str]

    def lookup(self, domain):
        if self.exceptions:
            labels = normalize(domain)
            if labels is not None:
                canonical = ".".join(labels)
                if canonical in self.exceptions:
                    return Decision("allow", "user_exception", (canonical,))
        return self._index.lookup(domain)


class CatalogSession:
    """Within one owning session, a short lock publishes a fully prepared view."""

    def __init__(self, store):
        self._store = store
        self._writers = Lock()
        self._publication = Lock()
        with store.transaction(write=False) as db:
            _, active, _ = store.state(db)
            rules = store.load(db, active) if active is not None else []
            exceptions = frozenset(domain for domain, in db.execute("SELECT domain FROM user_exception"))
        self._view = CatalogView(active, prepare_index(rules), exceptions)

    def snapshot(self):
        with self._publication:
            return self._view

    def lookup(self, domain):
        return self.snapshot().lookup(domain)

    def _publish(self, view):
        with self._publication:
            self._view = view

    def activate(self, bundle, cancelled=lambda: False):
        with self._writers:
            check_cancelled(cancelled)
            version, rules = self._store.validate(bundle)
            current = self.snapshot()
            replacement = CatalogView(version, prepare_index(rules), current.exceptions)
            self._store.activate(bundle, cancelled)
            self._publish(replacement)
            return version

    def restore_previous(self):
        with self._writers:
            with self._store.transaction(write=False) as db:
                _, _, previous = self._store.state(db)
                if previous is None:
                    raise CatalogError("no previous validated catalog")
                rules = self._store.load(db, previous)
            current = self.snapshot()
            replacement = CatalogView(previous, prepare_index(rules), current.exceptions)
            self._store.restore_previous()
            self._publish(replacement)
            return previous

    def add_user_exception(self, domain):
        if not canonical_synthetic_name(domain):
            raise CatalogError("invalid synthetic user exception")
        with self._writers:
            current = self.snapshot()
            replacement = replace(current, exceptions=current.exceptions | {domain})
            self._store.add_user_exception(domain)
            self._publish(replacement)
