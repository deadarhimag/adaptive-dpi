"""Emit an AndroidTest-only diff for one explicitly approved isolated fixture."""
import argparse
import difflib
import ipaddress
import json
from pathlib import Path
import subprocess

PIN = "4d94803bf984d585780a46907b1e481f697613ba"
PACKAGE = "org/adaptivedpi/android/"
KT = "app/src/androidTest/kotlin/" + PACKAGE + "ApplicationTransportInstrumentedTest.kt"
JAVA = "app/src/androidTest/java/" + PACKAGE + "AppTransportProbe.java"
OLD_ALIAS = ".".join(map(str, (10, 0, 2, 2)))

def once(source, old, new):
    if source.count(old) != 1:
        raise ValueError("unexpected source anchor")
    return source.replace(old, new)

def address(profile):
    if set(profile) != {"fixture", "network"}:
        raise ValueError("expected fixture and network")
    host = ipaddress.IPv4Address(profile["fixture"])
    net = ipaddress.IPv4Network(profile["network"], strict=True)
    private = [ipaddress.IPv4Network((prefix, size)) for prefix, size in
               [(0x0a000000, 8), (0xac100000, 12), (0xc0a80000, 16)]]
    if not any(net.subnet_of(block) for block in private) or host not in net:
        raise ValueError("fixture outside private test subnet")
    if host in (net.network_address, net.broadcast_address) or str(host) == OLD_ALIAS:
        raise ValueError("fixture is not a physical LAN host")
    return str(host)

def sources(repo, profile):
    def read(path):
        return subprocess.check_output(["git", "-c", "safe.directory=" + repo.as_posix(),
                "-C", str(repo), "show", PIN + ":" + path]).decode()
    host = address(profile)
    kotlin, java = read(KT), read(JAVA)
    pattern = f'assertEquals("{OLD_ALIAS}", target)'
    k = once(kotlin, pattern, 'assertEquals(AppTransportProbe.CAPACITY_FIXTURE, target)')
    start = 'fun researchMixedCapacityRetainsUdpAtBoundary() = runBlocking<Unit> {\n        val target = researchTarget()'
    k = once(k, start, start.replace('researchTarget()', 'researchTarget(AppTransportProbe.CAPACITY_FIXTURE)'))
    k = once(k, 'private fun researchTarget(): String', f'private fun researchTarget(expected: String = "{OLD_ALIAS}"): String')
    k = once(k, f'assertEquals("{OLD_ALIAS}", it)', 'assertEquals(expected, it)')
    anchor = '    static final class HevCapacityProbe {'
    # Belongs to the outer AppTransportProbe, accessible to the instrumentation package.
    field = f'    static final String CAPACITY_FIXTURE = "{host}";\n\n'
    marker = '    /** Удерживает синтетические сокеты отдельного UID между запросами AndroidTest. */\n'
    j = once(java, marker + anchor, field + marker + anchor)
    old = f'if (!"{OLD_ALIAS}".equals(ip.getHostAddress()) || ticket <= 0'
    j = once(j, old, 'if (!CAPACITY_FIXTURE.equals(ip.getHostAddress()) || ticket <= 0')
    return [(KT, kotlin, k), (JAVA, java, j)]

def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", type=Path, required=True)
    parser.add_argument("--profile", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    pairs = sources(args.repo.resolve(), json.loads(args.profile.read_bytes()))
    patch = "".join("".join(difflib.unified_diff(before.splitlines(True), after.splitlines(True),
                    fromfile="a/" + name, tofile="b/" + name)) for name,before,after in pairs)
    with args.output.open("xb") as stream:
        stream.write(patch.encode())

if __name__ == "__main__":
    main()
