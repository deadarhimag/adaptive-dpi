"""Автономная проекция профилей §3.9 для синтетических записей."""

from datetime import datetime, timezone


_TRANSPORTS = ("cellular", "wifi", "ethernet")

# Закрытый каталог автономного стенда. Идентификаторы назначены записям
# фикстуры независимо от адресов. Снимок не расширяет ни один набор.
_FACT_SOURCES = {
    "00000000-0000-4000-8000-000000000001": "00000000-0000-4000-8000-000000000011",
    "00000000-0000-4000-8000-000000000009": "00000000-0000-4000-8000-000000000012",
    "00000000-0000-4000-8000-00000000000a": "00000000-0000-4000-8000-000000000013",
}
_CLASSES = ("00000000-0000-4000-8000-000000000002",)
_MECHANISMS = ("00000000-0000-4000-8000-000000000003",)
_NAME_KEYS = ("00000000-0000-4000-8000-000000000004",)
_OPERATIONS = (
    "00000000-0000-4000-8000-000000000005",
    "00000000-0000-4000-8000-000000000006",
)
_FACT_VARIANTS = (
    "00000000-0000-4000-8000-000000000007",
    "00000000-0000-4000-8000-000000000008",
)
_OPERATION_VARIANTS = ("00000000-0000-4000-8000-000000000007",)
_OPERATORS = ("00101",)


def _registered(value, choices, field):
    if type(value) is not str or value not in choices:
        raise ValueError(f"Недопустимое поле: {field}")
    return value


def _confirmed_at(value):
    if type(value) is not datetime or type(value.tzinfo) is not timezone:
        raise ValueError("Недопустимое поле: confirmedAt")
    try:
        return value.astimezone(timezone.utc).isoformat().removesuffix("+00:00") + "Z"
    except OverflowError:
        raise ValueError("Недопустимое поле: confirmedAt") from None


def _count(value):
    if type(value) is not int or value < 0:
        raise ValueError("Недопустимый счётчик свидетельств")
    return value


def _signature(source):
    transport = _registered(source["transport"], _TRANSPORTS, "signature.transport")
    result = {"transport": transport}
    if transport == "cellular" and "operator" in source:
        result["operator"] = _registered(source["operator"], _OPERATORS, "signature.operator")
    return result


def _params(source, choices):
    if "variant" not in source:
        return {}
    return {"variant": _registered(source["variant"], choices, "params.variant")}


def _fact(source):
    fact_id = _registered(source["id"], _FACT_SOURCES, "fact.id")
    scope_kind = source["scope"]["kind"]
    scope = {"kind": scope_kind}
    if scope_kind == "class":
        scope["value"] = _registered(source["scope"]["value"], _CLASSES, "scope.value")
    result = {
        "id": fact_id,
        "sourceId": _FACT_SOURCES[fact_id],
        "mechanism": _registered(source["mechanism"], _MECHANISMS, "fact.mechanism"),
        "scope": scope,
        "params": _params(source["params"], _FACT_VARIANTS),
        "for": _count(source["for"]),
        "against": _count(source["against"]),
    }
    if source.get("confirmedAt") is not None:
        result["confirmedAt"] = _confirmed_at(source["confirmedAt"])
    return result


def _operation(source):
    return {
        "name": _registered(source["name"], _OPERATIONS, "operation.name"),
        "params": _params(source["params"], _OPERATION_VARIANTS),
    }


def _measure(source):
    return {
        "key": {"kind": "name", "id": _registered(source["key"]["id"], _NAME_KEYS, "key.id")},
        "operations": [_operation(operation) for operation in source["operations"]],
    }


def project_network_profiles(snapshot):
    """Вернуть JSON-совместимые профили из типизированного снимка стенда."""
    return {
        "profiles": [
            {
                "signature": _signature(profile["signature"]),
                "facts": [
                    _fact(fact)
                    for fact in profile["facts"]
                    if fact["scope"]["kind"] in ("network", "class")
                ],
                "measures": [
                    _measure(measure)
                    for measure in profile["measures"]
                    if measure["key"]["kind"] == "name"
                ],
            }
            for profile in snapshot["profiles"]
        ],
    }
