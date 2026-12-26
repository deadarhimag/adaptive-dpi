"""Офлайн-подготовка строгих констант V2 по отдельно закреплённому плану."""
import argparse
import ast
import hashlib
import json
from pathlib import Path
import re
import sys


SLOTS = {b"COMMIT": "commit", b"TREE": "tree", b"CI_RUN_ID": "runId", b"CI_ATTEMPT": "attempt"}
ASSIGNMENT = re.compile(rb"(?m)^[ \t]*(COMMIT|TREE|CI_RUN_ID|CI_ATTEMPT)[ \t]*=[^\r\n]*")
NAMES = {name.decode("ascii") for name in SLOTS}


def require(condition, message):
    if not condition:
        raise ValueError(message)


def hex_id(value, length):
    return isinstance(value, str) and re.fullmatch(rf"[0-9a-f]{{{length}}}", value) is not None


def sha(data):
    return hashlib.sha256(data).hexdigest()


def unique_json(pairs):
    result = dict(pairs)
    require(len(pairs) == len(result), "повторяющееся поле плана")
    return result


def pins(record):
    require(isinstance(record, dict) and record.keys() == set(SLOTS.values()), "неверный набор pins")
    require(all(hex_id(record[key], 40) for key in ("commit", "tree")), "нужны полные Git SHA")
    require(all(type(record[key]) is int and record[key] > 0 for key in ("runId", "attempt")),
            "нужны положительные runId и attempt")
    return record


def assignment(slot, value):
    literal = str(value) if type(value) is int else f'"{value}"'
    return slot + b" = " + literal.encode("ascii")


def other_binding(node):
    if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.ExceptHandler,
                         ast.MatchAs, ast.MatchStar)):
        return node.name
    if isinstance(node, ast.MatchMapping):
        return node.rest
    if isinstance(node, ast.alias):
        return node.asname or node.name.split(".", 1)[0]
    if isinstance(node, ast.arg):
        return node.arg
    return None


def static_slots(base_bytes, before):
    try:
        module = ast.parse(base_bytes)
    except SyntaxError as error:
        raise ValueError("базовый wrapper не разобран как Python") from error

    slots = {}
    for statement in module.body:
        if not (isinstance(statement, ast.Assign) and len(statement.targets) == 1
                and isinstance(statement.targets[0], ast.Name) and statement.targets[0].id in NAMES):
            continue
        name = statement.targets[0].id
        expected = before[SLOTS[name.encode("ascii")]]
        require(name not in slots and isinstance(statement.value, ast.Constant)
                and type(statement.value.value) is type(expected) and statement.value.value == expected
                and statement.col_offset == 0 and statement.lineno == statement.end_lineno,
                "ожидается одно каноническое присваивание константы верхнего уровня")
        slots[name] = statement
    require(slots.keys() == NAMES, "отсутствует самостоятельное присваивание одного из pins")

    permitted = {id(statement.targets[0]) for statement in slots.values()}
    for node in ast.walk(module):
        if isinstance(node, ast.Name) and isinstance(node.ctx, (ast.Store, ast.Del)):
            require(node.id not in NAMES or id(node) in permitted, "дополнительная запись или удаление pin")
        if isinstance(node, ast.alias):
            require(node.name != "*", "звёздочный импорт может связать имя pin")
        require(other_binding(node) not in NAMES, "дополнительное связывание имени pin")

    line_offsets = [0]
    for line in base_bytes.splitlines(keepends=True):
        line_offsets.append(line_offsets[-1] + len(line))
    matches = list(ASSIGNMENT.finditer(base_bytes))
    require(len(matches) == len(SLOTS) and {match[1] for match in matches} == SLOTS.keys(),
            "обнаружена лишняя или отсутствующая текстовая строка pin")
    for match in matches:
        slot = match[1]
        statement = slots[slot.decode("ascii")]
        require(match.start() == line_offsets[statement.lineno - 1]
                and match[0] == assignment(slot, before[SLOTS[slot]]),
                "текстовая строка pin не совпала с разобранным присваиванием")
    return matches


def prepare(base_bytes, plan_bytes, approved_plan_sha256):
    require(hex_id(approved_plan_sha256, 64) and sha(plan_bytes) == approved_plan_sha256,
            "нужен отдельно утверждённый SHA-256 плана")
    plan = json.loads(plan_bytes, object_pairs_hook=unique_json)
    require(isinstance(plan, dict) and plan.keys() == {"schema", "baseScriptSha256", "before", "after"}
            and plan["schema"] == "offline-v2-profile-preparation/v1", "неизвестная схема плана")
    require(hex_id(plan["baseScriptSha256"], 64) and sha(base_bytes) == plan["baseScriptSha256"],
            "байты базового wrapper не совпадают с планом")
    before, after = pins(plan["before"]), pins(plan["after"])
    matches = static_slots(base_bytes, before)

    result = []
    offset = 0
    for match in matches:
        slot = match[1]
        name = SLOTS[slot]
        result.extend((base_bytes[offset:match.start()], assignment(slot, after[name])))
        offset = match.end()
    result.append(base_bytes[offset:])
    return b"".join(result)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base", type=Path, required=True)
    parser.add_argument("--plan", type=Path, required=True)
    parser.add_argument("--approved-plan-sha256", required=True)
    args = parser.parse_args()
    try:
        result = prepare(args.base.read_bytes(), args.plan.read_bytes(), args.approved_plan_sha256)
    except (OSError, ValueError, RecursionError) as error:
        parser.exit(1, f"Профиль не подготовлен. {error}\n")
    sys.stdout.buffer.write(result)


if __name__ == "__main__":
    main()
