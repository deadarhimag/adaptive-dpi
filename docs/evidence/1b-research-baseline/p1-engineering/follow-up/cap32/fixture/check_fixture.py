import ipaddress
import json
from pathlib import Path
import subprocess
import sys
import tempfile
from prepare_fixture_diff import KT, JAVA, OLD_ALIAS, address, sources

def check(ok, name):
    if not ok:
        raise ValueError(name)
    return name

def main():
    repo = Path(sys.argv[1]).resolve()
    # Synthetic endpoints exist only in this offline source-level test.
    fixture = str(ipaddress.IPv4Address(0xac160517))
    network = str(ipaddress.IPv4Network((0xac160500, 24)))
    profile = {"fixture":fixture, "network":network}
    checks = []
    for label, bad in [
        ("foreign_subnet", {**profile, "network":str(ipaddress.IPv4Network((0xac160400, 24)))}),
        ("subnet_id", {**profile, "fixture":str(ipaddress.IPv4Address(0xac160500))}),
        ("broadcast", {**profile, "fixture":str(ipaddress.IPv4Address(0xac1605ff))}),
        ("public_subnet", {"network":str(ipaddress.IPv4Network((0xc0000200,24))), "fixture":str(ipaddress.IPv4Address(0xc0000217))}),
        ("emulator_alias", {"network":str(ipaddress.IPv4Network((0x0a000200,24))), "fixture":OLD_ALIAS}),
        ("hostname", {**profile, "fixture":"localhost"}),
        ("extra_value", {**profile, "any":True}),
    ]:
        try:
            address(bad)
        except ValueError:
            checks.append(label + "_rejected")
        else:
            raise ValueError(label)
    pairs = sources(repo, profile)
    kt, java = (row[2] for row in pairs)
    checks.append(check(kt.count("AppTransportProbe.CAPACITY_FIXTURE") == 2, "two_selected_test_paths_share_pin"))
    checks.append(check(java.count(f'"{fixture}"') == 1 and
                        "if (!CAPACITY_FIXTURE.equals(ip.getHostAddress()) || ticket <= 0" in java,
                        "helper_exact_single_pin_before_slot_operations"))
    checks.append(check(f'expected: String = "{OLD_ALIAS}"' in kt and
                        f'require("{OLD_ALIAS}".equals(ip.getHostAddress()) && ticket > 0' in java,
                        "unrelated_Kotlin_default_and_outer_IPC_guard_keep_emulator_alias"))
    with tempfile.TemporaryDirectory() as work:
        root = Path(work)
        for name, old, _ in pairs:
            path = root / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(old.encode())
        cfg, patch = root / "synthetic.json", root / "private.patch"
        cfg.write_bytes(json.dumps(profile).encode())
        subprocess.run([sys.executable,"-B",str(Path(__file__).with_name("prepare_fixture_diff.py")),
                        "--repo",str(repo),"--profile",str(cfg),"--output",str(patch)],check=True)
        for reverse in [False, True]:
            cmd = ["git","-c","core.autocrlf=false","apply"]
            if reverse:
                cmd.append("--reverse")
            subprocess.run([*cmd, str(patch)], cwd=root, check=True)
            checks.append(check(all((root / name).read_bytes() == (old if reverse else new).encode()
                                    for name, old, new in pairs), "reverse_exact" if reverse else "apply_exact"))
    print(json.dumps({"checks": checks, "revision":"4d94803bf984d585780a46907b1e481f697613ba",
                      "compiled":False,"physical_execution":False}, indent=2))

if __name__ == "__main__":
    main()
