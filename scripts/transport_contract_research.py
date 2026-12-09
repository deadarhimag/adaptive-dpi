"""Изолированный контракт транспорта. Ввод и вывод здесь представлены байтами в памяти."""

from collections import deque
from dataclasses import dataclass
from enum import Enum

from network_observation_research import NetworkObservations


class Phase(Enum):
    OPENING = "opening"
    OPEN = "open"
    CLOSING = "closing"


@dataclass(frozen=True, eq=False)
class Connection:
    """Токен принадлежит записи владельца только по идентичности экземпляра."""
    network: int
    incarnation: int
    slot: int
    route: str = "forward"


@dataclass(frozen=True)
class Delivery:
    status: str
    forwarded: bytes = b""


@dataclass(frozen=True)
class Observation:
    connection: Connection
    byte_count: int


class TransportContract:
    """Commands are serialized. Cross-thread and OS behavior require other adapters."""

    def __init__(self, *, flow_limit, observer_limit, chunk_limit):
        limits = ((flow_limit, 1), (observer_limit, 0), (chunk_limit, 1))
        if any(type(value) is not int or value < minimum for value, minimum in limits):
            raise ValueError("invalid resource budget")
        self._network = NetworkObservations()
        self.flow_limit = flow_limit
        self.observer_limit = observer_limit
        self.chunk_limit = chunk_limit
        self._serial = 0
        self._flows = {}
        self._pending = deque()
        self._observer_available = True

    @property
    def owned(self):
        return len(self._flows)

    @property
    def waiting(self):
        return len(self._pending)

    @property
    def network_epoch(self):
        return self._network.generation if self._network.handle is not None else None

    def select_network(self, handle):
        if not isinstance(handle, str) or not handle:
            raise ValueError('missing synthetic network handle')
        epoch = self._network.select(handle)
        self._retire_network()
        return epoch

    def lose_network(self, epoch):
        if not self._network.lose(epoch):
            return False
        self._retire_network()
        return True

    def _retire_network(self):
        self._flows = {slot: (ref, Phase.CLOSING) for slot, (ref, _) in self._flows.items()}
        self._pending.clear()

    def prepare(self, epoch, slot, *, route="forward"):
        active_epoch = self.network_epoch
        if (active_epoch is None or epoch != active_epoch
                or type(slot) is not int or slot < 0
                or slot in self._flows or len(self._flows) == self.flow_limit):
            return None
        self._serial += 1
        ref = Connection(epoch, self._serial, slot, route)
        self._flows[slot] = (ref, Phase.OPENING)
        return ref

    def phase(self, ref):
        record = self._flows.get(ref.slot)
        return record[1] if record and record[0] is ref else None

    def finish_open(self, ref, *, prepared):
        if self.phase(ref) != Phase.OPENING:
            return False
        if prepared:
            self._flows[ref.slot] = (ref, Phase.OPEN)
        else:
            self._release(ref)
        return True

    def close(self, ref):
        if self.phase(ref) != Phase.OPEN:
            return False
        self._flows[ref.slot] = (ref, Phase.CLOSING)
        return True

    def cancelled(self, ref):
        """Record completed cancellation after ownership has actually been released."""
        if self.phase(ref) is None:
            return False
        self._release(ref)
        return True

    def finish_close(self, ref):
        if self.phase(ref) != Phase.CLOSING:
            return False
        self._release(ref)
        return True

    def _release(self, ref):
        del self._flows[ref.slot]
        self._pending = deque(entry for entry in self._pending if entry.connection != ref)

    def deliver(self, ref, payload, *, accepted=None):
        if self.phase(ref) != Phase.OPEN:
            return Delivery("inactive")
        if type(payload) is not bytes or len(payload) > self.chunk_limit:
            return Delivery("outside_budget")
        size = len(payload) if accepted is None else accepted
        if type(size) is not int or not 0 <= size <= len(payload):
            raise ValueError("invalid reported progress")
        if size and self._observer_available and self.waiting < self.observer_limit:
            self._pending.append(Observation(ref, size))
        return Delivery("complete" if size == len(payload) else "partial", payload[:size])

    def set_observer_available(self, available):
        self._observer_available = available
        if not available:
            self._pending.clear()

    def take_observation(self):
        while self._pending:
            event = self._pending.popleft()
            if self.phase(event.connection) == Phase.OPEN:
                return event
        return None
