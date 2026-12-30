"""Чтение формата v1 и проверка связей, которые не описывает JSON Schema."""
import json
import re
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path


class InputError(ValueError):
    pass


def reject_constant(token):
    raise InputError(f"Недопустимое число {token}")


def unique_keys(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise InputError(f"Повтор ключа JSON {key!r}")
        result[key] = value
    return result


def read_json(path):
    try:
        return json.loads(
            path.read_text(encoding="utf-8"), parse_float=Decimal,
            parse_constant=reject_constant, object_pairs_hook=unique_keys,
        )
    except (ValueError, ArithmeticError, OSError) as error:
        raise InputError(f"{path}: {error}") from error


def matches_type(value, name):
    types = {
        "object": (dict,), "array": (list,), "string": (str,),
        "integer": (int,), "number": (int, Decimal),
        "boolean": (bool,), "null": (type(None),),
    }
    return type(value) in types[name]


def require(ok, field, message):
    if not ok:
        raise InputError(f"{field}: {message}")


def schema_check(value, schema, defs, field):
    """Подмножество Draft 2020-12, использованное в поставляемой схеме."""
    if "$ref" in schema:
        schema = defs[schema["$ref"].split("/")[-1]]
    if "anyOf" in schema:
        errors = []
        for candidate in schema["anyOf"]:
            try:
                schema_check(value, candidate, defs, field)
                return
            except InputError as error:
                errors.append(str(error))
        raise InputError(" / ".join(errors))
    if "type" in schema:
        require(matches_type(value, schema["type"]), field,
                f"ожидается тип {schema['type']}")
    if "const" in schema:
        constant = schema["const"]
        require(type(value) is type(constant) and value == constant,
                field, f"ожидается значение {constant}")
    if "enum" in schema:
        require(value in schema["enum"], field, f"допускаются {schema['enum']}")
    if "properties" in schema:
        missing = set(schema["required"]) - value.keys()
        unknown = value.keys() - schema["properties"].keys()
        require(not (missing or unknown), field,
                f"пропущены {sorted(missing)}, неизвестны {sorted(unknown)}")
        for key, prop in schema["properties"].items():
            schema_check(value[key], prop, defs, f"{field}.{key}")
    if "items" in schema:
        require(schema.get("minItems", 0) <= len(value) <=
                schema.get("maxItems", len(value)), field, "недопустимое число элементов")
        for index, item in enumerate(value):
            schema_check(item, schema["items"], defs, f"{field}[{index}]")
        if schema.get("uniqueItems"):
            require(len(set(value)) == len(value), field, "повтор элемента")
    if "minLength" in schema:
        require(len(value.strip()) >= schema["minLength"], field, "пустая строка")
    if "pattern" in schema:
        require(re.fullmatch(schema["pattern"], value), field, "неверный формат строки")
    if type(value) in (int, Decimal):
        number = Decimal(value)
        require(number.copy_abs() <= 10**16 and number.as_tuple().exponent >= -18,
                field, "число вне представимого диапазона v1")
        for key, ok in (
            ("minimum", lambda bound: value >= bound),
            ("maximum", lambda bound: value <= bound),
            ("exclusiveMinimum", lambda bound: value > bound),
        ):
            if key in schema:
                require(ok(schema[key]), field, f"нарушено ограничение {key}")


def identity(measurement):
    return tuple(measurement[k] for k in ("scope", "unit", "source", "direction"))


def bounds(span):
    return span["start_s"], span["end_s"]


def union(spans):
    merged = []
    for start, end in sorted(spans):
        if merged and start <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(end, merged[-1][1]))
        else:
            merged.append((start, end))
    return merged


def inside(inner, outer):
    return outer[0] <= inner[0] < inner[1] <= outer[1]


def coverage_spans(coverage, window, reason, field):
    for span in coverage:
        require(inside(bounds(span), window), field, "покрытие за границами окна")
    merged = union(map(bounds, coverage))
    require(merged == [window] or reason, field, "пробел без причины")
    return merged


def check_resources(record, window, field):
    merged = coverage_spans(record["coverage"], window, record["missing_reason"], field)
    period = record["period_s"]
    times = sorted(sample["time_s"] for sample in record["samples"])
    require(len(set(times)) == len(times), field, "повтор времени отсчёта")
    for time in times:
        require((time - window[0]) % period == 0 and
                any(start <= time < end for start, end in merged),
                field, "ресурсный отсчёт вне покрытия или сетки 5 с")
    expected = sum((end - window[0] - 1) // period -
                   (start - window[0] - 1) // period for start, end in merged)
    require(len(times) == expected, field, "пропуск отсчёта внутри заявленного покрытия")
    for span in record["idle_intervals"]:
        require(any(inside(bounds(span), cover) for cover in merged),
                field, "интервал без данных за границами покрытия")


def check_observation(obs):
    field = obs["observation_id"]
    interval = obs["interval"]
    window = bounds(interval)
    duration = interval["duration_s"]
    require(window[1] - window[0] == duration, field, "неверная длительность окна")
    require(interval["kind"] == "battery_window", field,
            "псевдоповтор: ресурсный отсчёт вместо измерения батареи")
    require(obs["mode"] in obs["sequence"], field, "режим отсутствует в последовательности")
    conditions = obs["conditions"]
    require(conditions["screen_on_s"] <= duration, field, "время экрана больше окна")
    require(obs["scenario"] != "idle" or not obs["work"]["useful_bytes"],
            field, "в простое заявлена полезная нагрузка")
    missing = {item["field"] for item in obs["limitations"]["missing"]}
    optional = {
        "interval.continuous": interval["continuous"],
        "conditions.brightness_pct": conditions["brightness_pct"],
        "work.first_byte_ms": obs["work"]["first_byte_ms"],
        "work.probe_bytes": obs["work"]["probe_bytes"],
        "resources": obs["resources"],
    }
    require(missing == {key for key, value in optional.items() if value is None} and
            len(missing) == len(obs["limitations"]["missing"]),
            field, "для каждого null требуется ровно одна причина limitations.missing")

    readings = obs["measurements"]
    require(len({identity(reading)[:3] for reading in readings}) == len(readings),
            field, "повтор канала измерения")
    for reading in readings:
        absent = any(reading[key] is None for key in ("start", "end", "resolution", "uncertainty"))
        require(absent == bool(reading["missing_reason"]), field,
                "причина пропуска показания или параметра точности обязательна при null")
        if reading["unit"] == "pp":
            require(reading["scope"] == "device" and reading["direction"] == "start_minus_end",
                    field, "уровень батареи относится к устройству и считается от начала к концу")
            require(all(reading[key] is None or reading[key] <= 100 for key in ("start", "end")),
                    field, "уровень батареи вне 0–100")
            require(reading["start"] is None or reading["start"] == conditions["initial_level_pct"],
                    field, "начальный уровень расходится с условиями окна")
    if obs["resources"] is not None:
        check_resources(obs["resources"], window, field)
    day = obs["daily"]
    require((day is not None) == (obs["scenario"] == "daily"), field,
            "daily обязателен только в суточном сценарии")
    if day is not None:
        require(day["weak_signal_s"] <= duration, field, "время слабого сигнала больше окна")
        merged = coverage_spans(day["coverage"], window, day["missing_reason"], field)
        for episode in day["episodes"]:
            require(any(inside(bounds(episode), cover) for cover in merged),
                    field, "эпизод за границами покрытия; разбейте его по границам наблюдения")


def check_series(series):
    series_id = series["series_id"]
    timeline = series["timeline"]
    origin = timeline["origin"]
    if timeline["kind"] == "relative":
        require(origin is None, series_id, "относительная шкала требует origin=null")
    else:
        require(origin is not None and re.fullmatch(
            r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z", origin),
            series_id, "origin ожидается в UTC YYYY-MM-DDTHH:MM:SSZ")
        try:
            datetime.fromisoformat(origin.replace("Z", "+00:00"))
        except ValueError as error:
            raise InputError(f"{series_id}: некорректная дата origin") from error

    repeat_windows = defaultdict(list)
    profile_windows = defaultdict(list)
    for obs in series["observations"]:
        check_observation(obs)
        repeat_windows[obs["group_id"], obs["repeat"]].append(obs)
        profile_windows[obs["profile_id"]].append(obs)
    for key, records in repeat_windows.items():
        modes = [obs["mode"] for obs in records]
        field = f"{series_id}/{key[0]}/{key[1]}"
        require(len(set(modes)) == len(modes), field, "повтор режима внутри повтора")
        sequence = records[0]["sequence"]
        require(all(obs["sequence"] == sequence for obs in records), field,
                "разные последовательности режимов внутри повтора")
        actual = sorted(records, key=lambda item: bounds(item["interval"]))
        require([obs["mode"] for obs in actual] == [mode for mode in sequence if mode in modes],
                field, "порядок окон расходится с sequence")
    for profile, records in profile_windows.items():
        spans = sorted(bounds(obs["interval"]) for obs in records)
        require(all(previous[1] <= current[0] for previous, current in zip(spans, spans[1:])),
                f"{series_id}/{profile}", "пересечение окон одного профиля, возможные псевдоповторы")


def load_plan(path):
    """Прочитай запланированные контролируемые группы отдельно от показаний."""
    document = read_json(path)

    def fields(value, keys, label):
        require(type(value) is dict and value.keys() == set(keys), path, f"неверные поля {label}")

    def entries(value, label):
        require(type(value) is list and bool(value), path, f"нужен непустой список {label}")
        return value

    def identifier(value, label):
        require(type(value) is str and bool(value.strip()), path, f"пустой {label}")
        return value

    fields(document, ("series",), "плана")
    plan = {}
    for series in entries(document["series"], "серий"):
        fields(series, ("series_id", "groups"), "серии")
        series_id = identifier(series["series_id"], "series_id")
        require(series_id not in plan, path, "повтор серии в плане")
        groups = plan[series_id] = {}
        for group in entries(series["groups"], "групп"):
            fields(group, ("group_id", "duration_s", "repeats"), "группы")
            group_id = identifier(group["group_id"], "group_id")
            duration = group["duration_s"]
            require(group_id not in groups and type(duration) is int and duration > 0, path,
                    "повтор группы или неверная длительность")
            repeats = {}
            for planned in entries(group["repeats"], "повторов"):
                fields(planned, ("repeat", "sequence"), "повтора")
                number, sequence = planned["repeat"], planned["sequence"]
                require(type(number) is int and number > 0 and number not in repeats, path, "неверный номер повтора")
                require(type(sequence) is list and len(sequence) == 3 and all(
                    type(mode) is str and mode in {"A", "B", "C"} for mode in sequence
                ) and len(set(sequence)) == 3, path, "sequence должна содержать A, B и C по одному разу")
                repeats[number] = sequence
            groups[group_id] = {"duration_s": duration, "repeats": repeats}
    return plan


def load_series(location, *, plan_path=None):
    schema = read_json(Path(__file__).with_name("energy.schema.json"))
    files = sorted(location.glob("*.json")) if location.is_dir() else [location]
    if plan_path is not None:
        files = [path for path in files if path.resolve() != plan_path.resolve()]
    require(files or (plan_path is not None and location.is_dir()), location, "нет файлов *.json")
    ids = set()
    series_ids = set()
    windows = defaultdict(list)
    timelines = {}
    series_list = []
    for source in files:
        series = read_json(source)
        schema_check(series, schema, schema["$defs"], str(source))
        check_series(series)
        key = series["series_id"]
        require(key not in series_ids, source, f"повтор серии {key}")
        series_ids.add(key)
        timeline = series["timeline"]
        signature = timeline["kind"], timeline["origin"]
        require(timelines.setdefault(timeline["id"], signature) == signature, source,
                "один timeline.id обозначает разные шкалы времени")
        origin_s = 0
        if timeline["kind"] == "utc":
            origin = datetime.fromisoformat(timeline["origin"].replace("Z", "+00:00"))
            origin_s = (origin - datetime(1970, 1, 1, tzinfo=timezone.utc)) // timedelta(seconds=1)
        for obs in series["observations"]:
            obs_id = obs["observation_id"]
            require(obs_id not in ids, source, f"повтор наблюдения {obs_id}")
            ids.add(obs_id)
            timeline_key = timeline["id"] if timeline["kind"] == "relative" else None
            key = (obs["profile_id"], timeline_key)
            start, end = bounds(obs["interval"])
            windows[key].append((origin_s + start, origin_s + end))
        series_list.append(series)
    for key, intervals in windows.items():
        ordered = sorted(intervals)
        require(all(a[1] <= b[0] for a, b in zip(ordered, ordered[1:])),
                key, "пересечение окон одного профиля на одной шкале")
    return sorted(series_list, key=lambda item: item["series_id"])
