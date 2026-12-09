"""An evidence model for application and resource identity. No network I/O."""

from dataclasses import dataclass
from ipaddress import ip_address

from domain_research import normalize
from transport_contract_research import Phase


@dataclass(frozen=True)
class Attribution:
    status: str
    resource: str | None = None
    candidates: tuple[str, ...] = ()


class ResourceEvidence:
    def __init__(self, transport, *, limit, max_age):
        if any(type(value) is not int or value < 1 for value in (limit, max_age)):
            raise ValueError("invalid observation budget")
        self.transport = transport
        self.limit = limit
        self.max_age = max_age
        self._clock = 0
        self._dns = {}
        self._direct = {}
        self._incomplete = None

    @property
    def retained(self):
        return len(self._dns) + len(self._direct)

    def prune(self, now):
        if type(now) is not int or now < self._clock:
            raise ValueError("observation time went backwards")
        self._clock = now
        epoch = self.transport.network_epoch
        if self._incomplete and (epoch != self._incomplete[0] or now >= self._incomplete[1]):
            self._incomplete = None
        self._dns = {key: expiry for key, expiry in self._dns.items() if key[0] == epoch and now < expiry}
        self._direct = {key: expiry for key, expiry in self._direct.items()
                        if self.transport.phase(key[0]) == Phase.OPEN and now < expiry}

    def remember_dns(self, epoch, uid, address, name, *, now, observed_at, ttl):
        self.prune(now)
        active_epoch = self.transport.network_epoch
        if active_epoch is None or epoch != active_epoch or not known_uid(uid):
            return False
        return self._keep(self._dns, (epoch, uid, str(ip_address(address))), name, observed_at, ttl)

    def remember_connection_name(self, ref, uid, name, *, now, observed_at, ttl):
        self.prune(now)
        if self.transport.phase(ref) != Phase.OPEN or not known_uid(uid):
            return False
        return self._keep(self._direct, (ref, uid), name, observed_at, ttl)

    def _keep(self, target, prefix, name, observed_at, ttl):
        if type(observed_at) is not int or type(ttl) is not int or not 0 <= observed_at <= self._clock or ttl < 1:
            return False
        expiry = observed_at + min(ttl, self.max_age)
        normalized = normalize(name)
        if expiry <= self._clock or normalized is None:
            return False
        key = (*prefix, ".".join(normalized))
        if key not in target and self.retained == self.limit:
            previous = self._incomplete[1] if self._incomplete else expiry
            self._incomplete = (self.transport.network_epoch, max(previous, expiry))
            return False
        target[key] = max(expiry, target.get(key, expiry))
        return True

    def identify(self, ref, uid, address, *, now):
        self.prune(now)
        if self.transport.phase(ref) != Phase.OPEN:
            return Attribution("inactive")
        if not known_uid(uid):
            return Attribution("unknown_uid")
        if self._incomplete:
            return Attribution("insufficient")
        if any(flow == ref and source_uid != uid for flow, source_uid, _ in self._direct):
            return Attribution("ambiguous")
        direct = tuple(sorted(name for flow, source_uid, name in self._direct if (flow, source_uid) == (ref, uid)))
        if len(direct) == 1:
            return Attribution("attributed", direct[0], direct)
        if len(direct) > 1:
            return Attribution("ambiguous", candidates=direct)
        prefix = (ref.network, uid, str(ip_address(address)))
        candidates = tuple(sorted(key[3] for key in self._dns if key[:3] == prefix))
        return Attribution("ambiguous" if len(candidates) > 1 else "insufficient", candidates=candidates)


def known_uid(uid):
    return type(uid) is int and uid >= 0
