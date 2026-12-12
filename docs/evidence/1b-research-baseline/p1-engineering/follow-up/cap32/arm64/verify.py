"""Static check for the two pinned AArch64 HEV images. Uses ELF symbol tables only."""
import argparse
import hashlib
import json
import struct
from pathlib import Path


PINS = {
    "A": "8b27faf775756f534ede75cfda95582bb80acc61fe7a8125620532cc8f260997",
    "B": "b4f727ff60da11e392db630976383dd3a5ce2cc2760fd8c064680efd87216912",
}
INSERT = "hev_socks5_tunnel_insert_session"
EVICT = "hev_socks5_tunnel_evict_session"
FIRST = "hev_list_first"


def require(condition, reason):
    if not condition:
        raise ValueError(reason)


def signed(value, width):
    return value - (1 << width) if value & (1 << (width - 1)) else value


def inspect(data, label):
    require(data[:6] == b"\x7fELF\x02\x01" and struct.unpack_from("<H", data, 18)[0] == 183,
            "expected AArch64 little-endian ELF64")
    section_offset = struct.unpack_from("<Q", data, 40)[0]
    entry_size, count = struct.unpack_from("<HH", data, 58)
    sections = [struct.unpack_from("<IIQQQQIIQQ", data, section_offset + i * entry_size) for i in range(count)]
    table, = [s for s in sections if s[1] == 2]
    strings = sections[table[6]]
    names = data[strings[4]:strings[4] + strings[5]]
    symbols = {}
    for pos in range(table[4], table[4] + table[5], table[9]):
        name, _, _, index, va, size = struct.unpack_from("<IBBHQQ", data, pos)
        symbol = names[name:names.index(b"\0", name)].decode()
        if symbol in (INSERT, EVICT, FIRST):
            symbols.setdefault(symbol, []).append((va, size, index))
    (start, size, index), = symbols[INSERT]
    section = sections[index]
    require(section[2] & 4 and section[3] <= start and start + size <= section[3] + section[5], "code outside executable section")
    offset = section[4] + start - section[3]
    words = struct.unpack_from("<" + "I" * (size // 4), data, offset)

    # In these two builds w8 is the incremented count, w9 is the configured maximum.
    require(words[9:12] == (0xb9460128, 0x11000508, 0xb9060128), "missing count increment")
    cmp_index, = [i for i, word in enumerate(words) if word == 0x6b090108]
    require(words[cmp_index-2:cmp_index] == (0xb9460108, 0xb94007e9), "wrong compare operands")
    branch = words[cmp_index+1]
    require(branch & 0xff000010 == 0x54000000, "missing conditional exit")
    cond = branch & 15
    require(cond == {"A": 11, "B": 13}[label], "unexpected signed exit condition")
    finish = cmp_index + 1 + signed((branch >> 5) & 0x7ffff, 19)
    require(words[finish:] == (0xa9417bfd, 0x910083ff, 0xd65f03c0), "exit does not lead to return")
    for step, symbol in ((finish-3, FIRST), (finish-2, EVICT)):
        word = words[step]
        require(word >> 26 == 0x25 and start + 4*(step + signed(word & 0x3ffffff,26)) in {candidate[0] for candidate in symbols[symbol]},
                "unexpected call target")
    loop = words[finish-1]
    require(loop >> 26 == 5 and finish-1 + signed(loop & 0x3ffffff,26) == cmp_index-3, "missing loop back")
    require(words[cmp_index+2] == 0x14000001 and words[cmp_index+3] == 0xd503201f and
            cmp_index+5 == finish-3, "unexpected fall-through path")
    return {"symbol": INSERT, "virtualAddress": hex(start), "compareAddress": hex(start+4*cmp_index),
            "exitBranchAddress": hex(start+4*(cmp_index+1)), "exitOpcode": hex(branch),
            "signedExit": "count < limit" if label == "A" else "count <= limit",
            "atEquality": "call evict(first)" if label == "A" else "return",
            "calls": [FIRST, EVICT], "elfMachine": 183}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("A", type=Path)
    parser.add_argument("B", type=Path)
    args = parser.parse_args()
    result = {}
    for label, path in vars(args).items():
        data = path.read_bytes()
        digest = hashlib.sha256(data).hexdigest()
        require(digest == PINS[label], "ELF pin mismatch")
        result[label] = dict(sha256=digest, **inspect(data,label))
        wrong = "A" if label == "B" else "B"
        try:
            inspect(data,wrong)
        except ValueError as exc:
            require(str(exc) == "unexpected signed exit condition", "unexpected rejection")
        else:
            raise AssertionError("opposite condition accepted")
    result["negativeControls"] = {"A_as_B":"rejected by instruction check", "B_as_A":"rejected by instruction check"}
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
