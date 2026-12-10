"""Classify attributable counter observations without treating missing data as a defect."""

from dataclasses import dataclass


ZERO = (0, 0)
EXACT = (5, 5)


@dataclass(frozen=True)
class Exchange:
    client_echo_exact: bool
    fixture_attempts: int
    fixture_echo_exact: bool
    evidence_complete: bool
    direct_endpoint_match: bool
    relay_endpoint_match: bool
    relay_first_reads: int
    relay_outcomes: int
    relay_payload: tuple[int, int]
    same_generation: bool
    raw_owner_match: bool | None
    publish_owner_match: bool | None
    raw_live: tuple[int, int] | None
    raw_final: tuple[int, int] | None
    published_live: tuple[int, int] | None
    published_final: tuple[int, int] | None
    window_isolated: bool | None
    io_completed: bool
    raw_sample_after_io: bool
    published_sample_after_io: bool
    raw_deadline_elapsed: bool
    publication_deadline_elapsed: bool
    live_sample_by_deadline: bool
    live_tun_pairs_advanced: bool | None
    raw_after_drain: tuple[int, int] | None
    drain_verified: bool
    final_ownership_proven: bool | None
    final_window_isolated: bool | None
    io_completed_by_final: bool


def path(exchange: Exchange) -> str:
    if not (exchange.client_echo_exact and exchange.fixture_attempts == 1
            and exchange.fixture_echo_exact and exchange.evidence_complete):
        return "UNRESOLVED"
    if exchange.direct_endpoint_match:
        if (not exchange.relay_endpoint_match and exchange.relay_first_reads == exchange.relay_outcomes == 0
                and exchange.relay_payload == ZERO):
            return "A_DIRECT"
        return "UNRESOLVED"
    if (exchange.relay_endpoint_match and exchange.relay_first_reads == exchange.relay_outcomes == 1
            and exchange.relay_payload == EXACT and exchange.same_generation):
        return "RELAY_CONFIRMED"
    return "UNRESOLVED"


def classify_live(exchange: Exchange) -> str:
    if exchange.window_isolated is not True:
        return "UNRESOLVED_WINDOW_ISOLATION"
    owners = (exchange.raw_owner_match, exchange.publish_owner_match)
    if False in owners:
        return "B_OWNER_MISMATCH"
    if None in owners:
        return "UNRESOLVED_COUNTER_OWNERSHIP"
    if not exchange.io_completed:
        return "UNRESOLVED_IO_COMPLETION"
    if not exchange.raw_sample_after_io or exchange.raw_live is None:
        return "UNRESOLVED_LIVE_SAMPLE_AFTER_IO"
    if exchange.raw_live != EXACT:
        return "C_RAW_ACCOUNTING" if exchange.raw_deadline_elapsed else "UNRESOLVED_RAW_INTERMEDIATE"
    if not exchange.published_sample_after_io or exchange.published_live is None:
        return "UNRESOLVED_LIVE_PUBLICATION_SAMPLE"
    if exchange.published_live != EXACT:
        return "C_LIVE_PUBLICATION" if exchange.publication_deadline_elapsed else "UNRESOLVED_PUBLICATION_INTERMEDIATE"
    if not exchange.live_sample_by_deadline or exchange.live_tun_pairs_advanced is not True:
        return "UNRESOLVED_LIVE_ACCEPTANCE"
    return "EVIDENCE_MATCH"


def classify_final(exchange: Exchange) -> str:
    if exchange.final_ownership_proven is not True or exchange.final_window_isolated is not True:
        return "UNRESOLVED_FINAL_SCOPE"
    if not exchange.io_completed_by_final:
        return "UNRESOLVED_FINAL_IO"
    if not exchange.drain_verified or None in (exchange.raw_after_drain, exchange.raw_final, exchange.published_final):
        return "UNRESOLVED_FINAL_SAMPLE"
    if exchange.raw_after_drain != EXACT or exchange.raw_final != EXACT:
        return "C_RAW_FINALIZATION"
    if exchange.published_final != EXACT:
        return "C_FINAL_PUBLICATION"
    return "EVIDENCE_MATCH"


def classify(exchange: Exchange) -> str:
    attribution = path(exchange)
    if attribution != "RELAY_CONFIRMED":
        return attribution
    live = classify_live(exchange)
    return classify_final(exchange) if live == "EVIDENCE_MATCH" else live
