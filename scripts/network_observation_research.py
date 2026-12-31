"""Pure ordering model for link and DNS observations in 1B.5/1B.7."""

from dataclasses import dataclass
from ipaddress import ip_address


@dataclass(frozen=True)
class LinkObservation:
    generation: int
    handle: str
    families: frozenset[int]
    dns: tuple[str, ...]

    def resolvers(self, family):
        if family not in self.families:
            return ()
        return tuple(address for address in self.dns if ip_address(address).version == family)


class NetworkObservations:
    """One serialized event owner issues a distinct generation for each selection."""

    def __init__(self):
        self.generation = 0
        self.handle = None
        self.observation = None

    def select(self, handle):
        self.generation += 1
        self.handle = handle
        self.observation = None
        return self.generation

    def update_link(self, generation, families, dns):
        if self.handle is None or generation != self.generation:
            return False
        supported = frozenset(families)
        if supported - {4, 6}:
            raise ValueError("unsupported address family")
        addresses = tuple(dict.fromkeys(str(ip_address(address)) for address in dns))
        self.observation = LinkObservation(generation, self.handle, supported, addresses)
        return True

    def lose(self, generation):
        if generation != self.generation or self.handle is None:
            return False
        self.handle = None
        self.observation = None
        return True
