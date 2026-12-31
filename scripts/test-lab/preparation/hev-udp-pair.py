"""Offline payload and comparability checks for a future paired HEV mixed receipt."""

import argparse
from copy import deepcopy
import json
from pathlib import Path
import re
import sys


TREE = "fb3a55e561907ba6d7a4cee3abc6eb29abc1713e"
OWNER = "shared-hev-worker"
ARMS = ("datagram", "framed")


def require(condition, reason):
    if not condition:
        raise ValueError(reason)


def check_pair(hev, document):
    family = document["family"]
    round_id = document["round"]
    rows = document["arms"]
    require(family in {name for name, *_ in hev.FAMILIES.values()} and type(round_id) is int and round_id in (1, 2),
            "unexpected family or experimental order")
    order = ARMS if round_id == 1 else ARMS[::-1]
    require([row["arm"] for row in rows] == list(order), "incomplete, duplicate or wrong paired arms")
    first, second = rows
    context = first["shared"]
    require(context == second["shared"], "HEV, fixture, environment or workload differs between arms")
    require(context["tree"] == TREE and context["mtu"] == hev.MTU and context["steps"] == hev.SERIES_STEPS
            and context["flows"] == hev.SERIES_FLOWS and context["resourceScope"] == OWNER,
            "receipt does not describe the agreed system boundary")
    require(all(re.fullmatch(r"[0-9a-f]{64}", context[key]) for key in ("hevSha256", "fixtureSha256", "environmentSha256")),
            "missing provenance digest")
    attempts = [row["attempt"] for row in rows]
    require(all(re.fullmatch(r"[0-9a-f]{32}", value) for value in attempts) and len(set(attempts)) == 2,
            "arms must be distinct owner attempts")
    return family, rows


def verify_sequential_windows(rows):
    first, second = (row["series"]["mixed"]["windowNs"] for row in rows)
    require(first[1] < second[0], "mixed measurements overlap or reuse the same window")


def verify_payload_window(hev, document):
    family, rows = check_pair(hev, document)
    expected = hev.expected_results(series=True, steps=hev.SERIES_STEPS)
    for row in rows:
        trial = row["series"]
        hev.verify_mixed(trial["upstream"], trial["downstream"], trial["mixed"], steps=hev.SERIES_STEPS)
        require(row["udp"] == expected[f"{family}-udp"] and row["dns"] == expected[f"{family}-dns"],
                "system payload or datagram count differs from the accepted fixture")
    verify_sequential_windows(rows)
    return {"scope": "paired-mixed-payload-replay", "family": family, "arms": [row["arm"] for row in rows],
            "ownerReleaseMustBeVerifiedSeparately": True}


def metadata_controls(hev):
    settings = {"resourceScope": OWNER, "tree": TREE, "mtu": hev.MTU, "steps": hev.SERIES_STEPS,
                "flows": hev.SERIES_FLOWS, "hevSha256": "1" * 64, "fixtureSha256": "2" * 64,
                "environmentSha256": "3" * 64}
    valid = {"family": "IPv4", "round": 1,
             "arms": [{"arm": arm, "attempt": str(index) * 32, "shared": settings.copy()}
                      for index, arm in enumerate(ARMS)]}
    check_pair(hev, valid)
    mutations = {
        "different-binary": lambda pair: pair["arms"][1]["shared"].update(hevSha256="4" * 64),
        "different-workload": lambda pair: pair["arms"][1]["shared"].update(steps=1),
        "separate-resource-boundary": lambda pair: [row["shared"].update(resourceScope="separate-loopback")
                                                    for row in pair["arms"]],
        "duplicate-owner-attempt": lambda pair: pair["arms"][1].update(attempt=pair["arms"][0]["attempt"]),
        "incorrect-order": lambda pair: pair["arms"].reverse(),
    }
    controls = {}
    for name, mutate in mutations.items():
        model = deepcopy(valid)
        mutate(model)
        try:
            check_pair(hev, model)
        except ValueError:
            controls[name] = "rejected"
        else:
            raise ValueError(f"mixed pair control accepted {name}")
    windows = [{"series": {"mixed": {"windowNs": [1, 200]}}},
               {"series": {"mixed": {"windowNs": [201, 300]}}}]
    verify_sequential_windows(windows)
    try:
        verify_sequential_windows([windows[0], deepcopy(windows[0])])
    except ValueError:
        controls["reused-or-overlapping-window"] = "rejected"
    else:
        raise ValueError("duplicate measurement window accepted")
    return {"scope": "synthetic-metadata-only", "controls": controls}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--project", required=True, type=Path)
    modes = parser.add_mutually_exclusive_group(required=True)
    modes.add_argument("--self-check", action="store_true")
    modes.add_argument("--verify", type=Path)
    args = parser.parse_args()
    sys.path.insert(0, str(args.project.resolve(strict=True) / "scripts/test-lab"))
    import hev_tun as hev
    data = metadata_controls(hev) if args.self_check else verify_payload_window(hev, json.loads(args.verify.read_bytes()))
    print(json.dumps(data, indent=2))


if __name__ == "__main__":
    main()
