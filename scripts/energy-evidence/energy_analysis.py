"""Расчётный CLI ENERGY-EVIDENCE-001 для контролируемых и суточных наблюдений."""
import argparse
from collections import Counter, defaultdict
from decimal import Decimal, localcontext
import json
from pathlib import Path
import statistics
import sys

from energy_input import InputError, bounds, identity, load_plan, load_series, union


COMPARISONS = (("B", "A"), ("C", "B"), ("C", "A"))
CONTEXT_FIELDS = ("profile_id", "android_version", "revision", "build_id",
                  "app_version", "scenario", "workload_id")
QUALITY_FIELDS = ("useful_bytes", "completed", "errors", "interruptions", "first_byte_ms")
PRECISION = ("resolution", "uncertainty")
ACCEPTANCE = {"threshold": "absent", "assessment": "not_performed",
              "conclusion": "insufficient_basis"}
UNITS = {"mAh": "мА·ч", "mWh": "мВт·ч", "pp": "п.п."}


def reason(status, code, detail=None):
    item = {"status": status, "code": code}
    if detail is not None:
        item["detail"] = detail
    return item


def summary(values):
    if not values:
        return None
    return {"n": len(values), "mean": statistics.mean(values),
            "median": statistics.median(values), "min": min(values), "max": max(values),
            "sample_sd": statistics.stdev(values) if len(values) > 1 else None}


def readings(obs):
    return {identity(reading): reading for reading in obs["measurements"]}


def consumption(reading):
    start, end = reading["start"], reading["end"]
    if start is None or end is None:
        return None
    delta = Decimal(end) - Decimal(start)
    return delta if reading["direction"] == "end_minus_start" else -delta


def normalized(obs, unit, amount):
    if amount is None:
        return {}
    hours = Decimal(obs["interval"]["duration_s"]) / 3600
    if unit == "mWh":
        return {"average_power_mW": amount / hours}
    if unit == "pp":
        return {"level_change_pp_per_hour": amount / hours}
    volume = obs["work"]["useful_bytes"]
    return {"average_current_mA": amount / hours,
            "charge_mAh_per_GiB": amount * 2**30 / volume if volume else None}


def coverage_record(spans, interval):
    window = bounds(interval)
    merged = union(map(bounds, spans))
    gaps = []
    cursor = window[0]
    for start, end in merged:
        if start > cursor:
            gaps.append([cursor, start])
        cursor = end
    if cursor < window[1]:
        gaps.append([cursor, window[1]])
    return {"coverage_s": sum(end - start for start, end in merged),
            "coverage_complete": merged == [window], "coverage_gaps_s": gaps}


def individual_issues(obs, reading, controlled):
    issues = []
    continuity = obs["interval"]["continuous"]
    if continuity is False:
        issues.append(reason("discontinuous", "battery_continuity_broken"))
    if continuity is None:
        issues.append(reason("incomplete", "battery_continuity_unknown"))
    if reading is None:
        issues.append(reason("incomplete", "channel_missing"))
    else:
        for field in ("start", "end", *PRECISION):
            if reading[field] is None:
                issues.append(reason("incomplete", f"measurement.{field}", reading["missing_reason"]))
    if controlled:
        if obs["scenario"] == "idle" and obs["conditions"]["screen_on_s"]:
            issues.append(reason("incomparable", "idle_screen_on"))
        if obs["conditions"]["charging"] != "off":
            issues.append(reason("incomparable", "charging_during_window"))
        if not obs["work"]["completed"]:
            issues.append(reason("incomparable", "work_incomplete"))
        if obs["scenario"] in {"active", "background"} and obs["work"]["first_byte_ms"] is None:
            issues.append(reason("incomplete", "work.first_byte_ms"))
        if obs["conditions"]["screen_on_s"] and obs["conditions"]["brightness_pct"] is None:
            issues.append(reason("incomplete", "conditions.brightness_pct"))
        for limitation in obs["limitations"]["noncomparable"]:
            issues.append(reason("incomparable", "declared_noncomparable", limitation))
        if obs["limitations"]["carryover"] is not None:
            issues.append(reason("incomparable", "carryover", obs["limitations"]["carryover"]))
    return issues


def differences(left, right, fields, prefix):
    return [f"{prefix}{field}" for field in fields if left[field] != right[field]]


def comparability(left, right):
    return (differences(left, right, CONTEXT_FIELDS, "") +
            differences(left["conditions"], right["conditions"], left["conditions"], "conditions.") +
            differences(left["work"], right["work"], QUALITY_FIELDS, "work.") +
            differences(left["interval"], right["interval"], ("duration_s",), "interval."))


def statuses(issues):
    return sorted({issue["status"] for issue in issues}) or ["suitable"]


def channel_view(key):
    return dict(zip(("scope", "unit", "source", "direction"), key))


def pair_record(records, high, low, key, group_issues):
    result = {"observations": {}, "reasons": list(group_issues), "arithmetic_difference": None,
              "eligible": False, "source_bound": None, "reference_consumption": None,
              "normalized_differences": {}}
    reasons = result["reasons"]
    data = {}
    for mode in (low, high):
        if mode not in records:
            reasons.append(reason("incomplete", f"{mode}.observation_missing"))
            continue
        obs = records[mode]
        reading = readings(obs).get(key)
        result["observations"][mode] = obs["observation_id"]
        data[mode] = obs, reading
        for issue in individual_issues(obs, reading, controlled=True):
            reasons.append({**issue, "code": f"{mode}.{issue['code']}"})
        if reading is None:
            candidates = list(readings(obs))
            for index, field in enumerate(("scope", "unit", "source", "direction")):
                if all(other[index] != key[index] for other in candidates):
                    reasons.append(reason("incomparable", f"{mode}.measurement.{field}"))
    if len(data) == 2:
        lower, lower_reading = data[low]
        upper, upper_reading = data[high]
        for field in comparability(lower, upper):
            reasons.append(reason("incomparable", field))
        can_subtract = (not group_issues and lower_reading is not None and upper_reading is not None
                        and lower["interval"]["continuous"] is True
                        and upper["interval"]["continuous"] is True)
        if can_subtract:
            lower_amount, upper_amount = map(consumption, (lower_reading, upper_reading))
            if lower_amount is not None and upper_amount is not None:
                result["arithmetic_difference"] = upper_amount - lower_amount
                result["reference_consumption"] = lower_amount
                result["eligible"] = not reasons
                if all(reading[field] is not None for reading in (lower_reading, upper_reading)
                       for field in PRECISION):
                    result["source_bound"] = sum(
                        Decimal(reading[field]) for reading in (lower_reading, upper_reading)
                        for field in PRECISION)
                if result["eligible"]:
                    before = normalized(lower, key[1], lower_amount)
                    after = normalized(upper, key[1], upper_amount)
                    result["normalized_differences"] = {
                        field: after[field] - value
                        if value is not None and after[field] is not None else None
                        for field, value in before.items()
                    }
    result["suitability"] = statuses(reasons)
    return result


def effect_summary(eligible, stats):
    if not eligible:
        return {"status": "insufficient_data", "reasons": ["no_eligible_pairs"],
                "magnitude_interpretation": "insufficient_data",
                "statistical_significance_assessed": False}
    deltas = [pair["arithmetic_difference"] for pair in eligible]
    distinguishable = all(abs(delta) > pair["source_bound"]
                          for delta, pair in zip(deltas, eligible))
    mixed = min(deltas) < 0 < max(deltas)
    reasons = []
    if len(deltas) == 1:
        reasons.append("dispersion_undefined_one_pair")
    if mixed:
        reasons.append("different_signs")
    if not distinguishable:
        reasons.append("difference_within_source_resolution_and_uncertainty")
    if stats["sample_sd"] is not None and stats["sample_sd"] >= abs(stats["mean"]):
        reasons.append("sample_sd_at_least_absolute_mean")
    observed = ("uncertain" if reasons else "same_direction_repeated_in_series")
    return {"status": observed, "reasons": reasons,
            "magnitude_interpretation": "uncertain",
            "magnitude_limitation": "no_universal_rule_for_dispersion_relative_to_difference",
            "source_distinguishable_in_all_eligible_pairs": distinguishable,
            "universal_dispersion_rule_available": False,
            "statistical_significance_assessed": False}


def analyze_comparison(pairs, low, repeats):
    eligible = [pair for pair in pairs if pair["eligible"]]
    references = [repeats[pair["repeat"]][low] for pair in eligible]
    heterogeneous = sorted({field for item in references[1:] for field in comparability(references[0], item)})
    comparable = [] if heterogeneous else eligible
    stats = summary([pair["arithmetic_difference"] for pair in comparable])
    denominator = statistics.mean([pair["reference_consumption"] for pair in comparable]) if comparable else None
    denominator_issue = None
    if heterogeneous:
        denominator_issue = "heterogeneous_recorded_conditions"
    elif denominator is None:
        denominator_issue = "no_eligible_pairs"
    elif denominator <= 0:
        denominator_issue = "nonpositive_reference_consumption"
    normal_keys = sorted({name for pair in comparable for name in pair["normalized_differences"]})
    suitability = statuses([issue for pair in pairs for issue in pair["reasons"]])
    if heterogeneous:
        suitability = sorted((set(suitability) - {"suitable"}) | {"incomparable"})
    elif eligible and "suitable" not in suitability:
        suitability.append("suitable")
    effect = effect_summary(comparable, stats)
    if heterogeneous:
        effect.update(status="uncertain", reasons=["heterogeneous_recorded_conditions"])
    return {
        "pairs": pairs, "eligible_pairs": len(eligible), "summary": stats,
        "heterogeneous_fields": heterogeneous,
        "suitability": suitability,
        "exclusions_by_reason": dict(sorted(Counter(
            issue["code"] for pair in pairs for issue in pair["reasons"]).items())),
        "effect": effect,
        "normalized_summaries": {
            name: summary([pair["normalized_differences"][name] for pair in comparable
                           if pair["normalized_differences"][name] is not None])
            for name in normal_keys
        },
        "relative_difference": {"percent": None if denominator_issue else 100 * stats["mean"] / denominator,
                                "denominator": denominator,
                                "denominator_mode": low,
                                "denominator_definition": "mean_consumption_in_eligible_pairs",
                                "unavailable_reason": denominator_issue},
    }


def baseline(members, channel, mode, group_issues, repeat_issues):
    records = []
    eligible = []
    for obs in members:
        if obs["mode"] != mode:
            continue
        reading = readings(obs).get(channel)
        amount = consumption(reading) if reading is not None else None
        issues = individual_issues(obs, reading, controlled=True) + repeat_issues[obs["repeat"]]
        records.append({"observation_id": obs["observation_id"], "consumption": amount,
                        "reasons": issues})
        if not issues:
            eligible.append((obs, amount))
    heterogeneity = sorted({field for obs, _ in eligible[1:]
                            for field in comparability(eligible[0][0], obs)})
    stats = None if group_issues or heterogeneity else summary([amount for _, amount in eligible])
    return {"observations": records, "summary": stats,
            "reasons": group_issues + [reason("incomparable", field) for field in heterogeneity],
            "effect": "within_mode_baseline_dispersion" if stats and stats["n"] > 1 else "insufficient_data"}


def planned_windows(repeats, planned, has_plan):
    roster = []
    for number in sorted(repeats.keys() | (planned["repeats"].keys() if planned else set())):
        records = repeats.get(number, {})
        planned_order = planned["repeats"].get(number) if planned else None
        declared_order = next(iter(records.values()))["sequence"] if records else None
        observed_order = [obs["mode"] for obs in sorted(records.values(), key=lambda obs: bounds(obs["interval"]))]
        issues = []
        if has_plan and planned_order is None:
            issues.append(reason("incomparable", "unplanned_repeat"))
        elif planned_order is not None and declared_order is not None and planned_order != declared_order:
            issues.append(reason("incomparable", "declared_order_differs_from_plan"))
        if planned is not None and any(obs["interval"]["duration_s"] != planned["duration_s"]
                                      for obs in records.values()):
            issues.append(reason("incomparable", "duration_differs_from_plan"))
        roster.append({"repeat": number, "planned_order": planned_order, "declared_order": declared_order,
                       "observed_order": observed_order,
                       "missing_modes": [mode for mode in (planned_order or declared_order or "ABC")
                                         if mode not in records],
                       "reasons": issues})
    return roster


def analyze_channel(members, repeats, key, group_issues, roster, has_plan):
    comparisons = {}
    for high, low in COMPARISONS:
        pairs = [dict(pair_record(repeats.get(window["repeat"], {}), high, low, key,
                                  group_issues + window["reasons"]),
                      repeat=window["repeat"], order=window["planned_order"] or window["declared_order"],
                      observed_order=window["observed_order"],
                      planned=window["planned_order"] is not None)
                 for window in roster]
        for pair in pairs:
            order, observed = pair["order"] or (), pair["observed_order"]
            if low in order and high in order:
                gap = order.index(high) - order.index(low)
                pair["declared_slot_gap"] = gap
                pair["slot_gap_confirmed"] = (low in observed and high in observed
                                               and observed.index(high) - observed.index(low) == gap)
            else:
                pair["declared_slot_gap"] = None
                pair["slot_gap_confirmed"] = False
        result = analyze_comparison(pairs, low, repeats)
        result["planned_pairs"] = sum(pair["planned"] for pair in pairs) if has_plan else None
        result["eligible_planned_pairs"] = sum(pair["eligible"] and pair["planned"] for pair in pairs) if has_plan else None
        by_order = defaultdict(list)
        for pair in pairs:
            by_order[tuple(pair["order"] or ())].append(pair)
        result["by_order"] = []
        for order, records in sorted(by_order.items()):
            stratum = analyze_comparison(records, low, repeats)
            result["by_order"].append({
                "order": list(order), "planned_pairs": sum(pair["planned"] for pair in records) if has_plan else None,
                "interpretation": "observed_windows_only",
                **{field: stratum[field] for field in ("eligible_pairs", "summary", "effect", "heterogeneous_fields")},
            })
        reasons = result["effect"]["reasons"]
        if not has_plan:
            reasons.append("plan_unavailable")
        elif result["eligible_planned_pairs"] != result["planned_pairs"]:
            reasons.append("planned_pair_coverage_incomplete")
        planned_pairs = [pair for pair in pairs if pair["eligible"] and pair["planned"]]
        declared_offsets = Counter(pair["declared_slot_gap"] for pair in planned_pairs)
        offsets = Counter(pair["declared_slot_gap"] for pair in planned_pairs if pair["slot_gap_confirmed"])
        result["eligible_planned_declared_slot_gaps"] = dict(sorted(declared_offsets.items()))
        if any(not pair["slot_gap_confirmed"] for pair in planned_pairs):
            reasons.append("observed_slot_gap_unconfirmed")
        low_first = sum(count for offset, count in offsets.items() if offset > 0)
        high_first = sum(count for offset, count in offsets.items() if offset < 0)
        result["eligible_planned_order_counts"] = {f"{low}_before_{high}": low_first,
                                                   f"{high}_before_{low}": high_first}
        result["eligible_planned_slot_gaps"] = dict(sorted(offsets.items()))
        if not low_first or not high_first:
            reasons.append("order_sensitivity_unassessed")
        elif any(count != offsets[-offset] for offset, count in offsets.items()):
            reasons.append("order_slot_gaps_unbalanced")
        if reasons and result["eligible_pairs"]:
            result["effect"]["status"] = "uncertain"
        comparisons[f"{high}-{low}"] = result
    checks = []
    for index, window in enumerate(roster):
        number = window["repeat"]
        ba, cb, ca = (comparisons[name]["pairs"][index]["arithmetic_difference"]
                      for name in ("B-A", "C-B", "C-A"))
        if None not in (ba, cb, ca):
            if ba + cb != ca:
                raise ArithmeticError(f"Нарушено C−A = (B−A) + (C−B), повтор {number}")
            checks.append(number)
    repeat_issues = {window["repeat"]: window["reasons"] for window in roster}
    return {"channel": channel_view(key), "comparisons": comparisons,
            "verified_triplet_repeats": checks,
            "within_mode": {mode: baseline(members, key, mode, group_issues, repeat_issues)
                            for mode in sorted({obs["mode"] for obs in members})}}


def observation_record(obs):
    resource = obs["resources"]
    resource_context = None
    if resource is not None:
        resource_context = {
            **resource, **coverage_record(resource["coverage"], obs["interval"]),
            "sample_count": len(resource["samples"]), "independent_battery_repeats": 0,
        }
    measures = []
    for key, reading in sorted(readings(obs).items()):
        amount = consumption(reading) if obs["interval"]["continuous"] is True else None
        issues = individual_issues(obs, reading, controlled=obs["scenario"] != "daily")
        measures.append({**reading, "consumption": amount, "suitability": statuses(issues),
                         "reasons": issues, "normalized": normalized(obs, key[1], amount)})
    return {**obs, "measurements": measures, "resources": resource_context}


def day_record(obs):
    info = obs["daily"]
    episodes = sorted(info["episodes"], key=lambda item: (*bounds(item), item["context"]))
    merged = union(map(bounds, episodes))
    previous_end = None
    detailed = []
    for episode in episodes:
        start, end = bounds(episode)
        detailed.append({**episode, "duration_s": end - start,
                         "gap_since_prior_activity_s": None if previous_end is None
                         else max(0, start - previous_end)})
        previous_end = end if previous_end is None else max(previous_end, end)
    return {"observation_id": obs["observation_id"], "mode": obs["mode"],
            "screen_on_s": obs["conditions"]["screen_on_s"],
            "charging": obs["conditions"]["charging"], "weak_signal_s": info["weak_signal_s"],
            "episodes": detailed, "observed_episode_union_s": sum(end - start for start, end in merged),
            "activity_intervals_s": merged, "attribution": "unconfirmed",
            "absence_applies_to_observed_intervals_only": True,
            **coverage_record(info["coverage"], obs["interval"]),
            "coverage_reason": info["missing_reason"]}


def daily_analysis(members):
    repeated = defaultdict(dict)
    days = {}
    for obs in members:
        repeated[obs["repeat"]][obs["mode"]] = obs
        days[obs["observation_id"]] = day_record(obs)
    comparisons = []
    for number, modes in sorted(repeated.items()):
        for high, low in COMPARISONS:
            if high not in modes or low not in modes:
                continue
            left, right = modes[low], modes[high]
            context_mismatches = differences(left, right, CONTEXT_FIELDS, "")
            left_readings, right_readings = readings(left), readings(right)
            channels = sorted(left_readings.keys() | right_readings.keys())
            for key in channels:
                if key[1] != "pp":
                    continue
                l_reading, r_reading = left_readings.get(key), right_readings.get(key)
                issues = [reason("incomparable", field) for field in context_mismatches]
                for mode, obs, reading in ((low, left, l_reading), (high, right, r_reading)):
                    issues.extend({**issue, "code": f"{mode}.{issue['code']}"}
                                  for issue in individual_issues(obs, reading, controlled=False))
                    if not days[obs["observation_id"]]["coverage_complete"]:
                        issues.append(reason("incomplete", f"{mode}.episode_coverage_gap",
                                             obs["daily"]["missing_reason"]))
                delta = None
                if (not context_mismatches and l_reading is not None and r_reading is not None
                        and all(obs["interval"]["continuous"] is True for obs in (left, right))):
                    before, after = consumption(l_reading), consumption(r_reading)
                    if before is not None and after is not None:
                        delta = after - before
                comparisons.append({"repeat": number, "comparison": f"{high}-{low}",
                                    "observations": [left["observation_id"], right["observation_id"]],
                                    "channel": channel_view(key), "arithmetic_level_difference_pp": delta,
                                    "different_conditions": comparability(left, right) +
                                    differences(left["daily"], right["daily"], ("weak_signal_s",), "daily."),
                                    "suitability": statuses(issues), "reasons": issues,
                                    "causal_product_conclusion": "unavailable"})
    return {"days": list(days.values()), "comparisons": comparisons,
            "effect": "observed_activity_only", "product_attribution": "unconfirmed"}


def analyze_group(group_id, members, planned, has_plan):
    controlled = [obs for obs in members if obs["scenario"] != "daily"]
    daily = [obs for obs in members if obs["scenario"] == "daily"]
    group_issues = [reason("incomparable", f"mixed_group.{field}")
                    for field in CONTEXT_FIELDS if len({obs[field] for obs in controlled}) > 1]
    if len({obs["interval"]["duration_s"] for obs in controlled}) > 1:
        group_issues.append(reason("incomparable", "mixed_group.interval.duration_s"))
    repeats = defaultdict(dict)
    for obs in controlled:
        repeats[obs["repeat"]][obs["mode"]] = obs
    channels = sorted({key for obs in controlled for key in readings(obs)})
    roster = planned_windows(repeats, planned, has_plan)
    return {
        "group_id": group_id, "scenarios": sorted({obs["scenario"] for obs in members}),
        "observation_count": len(members), "controlled_repeat_count": len(repeats),
        "planned_duration_s": planned["duration_s"] if planned else None,
        "window_roster": roster,
        "reasons": group_issues, "controlled": [
            analyze_channel(controlled, repeats, key, group_issues, roster, has_plan) for key in channels],
        "daily": daily_analysis(daily) if daily else None,
        "observations": [observation_record(obs) for obs in members],
        "product_acceptance": ACCEPTANCE,
    }


def analyze(series_list, plan=None):
    output = []
    with localcontext() as context:
        context.prec = 60
        observed = {series["series_id"]: series for series in series_list}
        for series_id in sorted(observed.keys() | (plan or {}).keys()):
            series = observed.get(series_id)
            planned = (plan or {}).get(series_id, {})
            by_group = defaultdict(list)
            for obs in series["observations"] if series else ():
                by_group[obs["group_id"]].append(obs)
            groups = [analyze_group(group_id, sorted(by_group.get(group_id, ()),
                                                     key=lambda obs: (obs["repeat"], obs["mode"])),
                                    planned.get(group_id), plan is not None)
                      for group_id in sorted(by_group.keys() | planned.keys())]
            output.append({"series_id": series_id, "synthetic": series["synthetic"] if series else None,
                           "timeline": series["timeline"] if series else None, "groups": groups,
                           "observations_missing": series is None})
    return {"report_version": 1, "series": output, "product_acceptance": ACCEPTANCE}


def display(value):
    return "—" if value is None else format(value, ".12g")


def reason_text(issue):
    return f"{issue['code']} ({issue['detail']})" if "detail" in issue else issue["code"]


def markdown(report):
    lines = [
        "# Энергопотребление по П12", "",
        "Эффект ограничен наблюдавшимися окнами. Статистическая значимость не оценивалась.",
        "Порог продуктовой приёмки отсутствует. Оценка приёмки не выполнялась.", "",
        "JSON содержит первичные показания, контекст, индивидуальные разности и причины.", "",
    ]
    for series in report["series"]:
        dataset = ("наблюдения серии отсутствуют" if series["observations_missing"] else
                   "синтетические данные" if series["synthetic"] else "данные измерений")
        lines += [f"## {series['series_id']}", "", f"Происхождение — {dataset}.", ""]
        for group in series["groups"]:
            lines += [f"### {group['group_id']}", "",
                      f"Наблюдений {group['observation_count']}. Сценарии — {', '.join(group['scenarios'])}.", ""]
            for item in group["window_roster"]:
                if item["missing_modes"] or item["reasons"]:
                    planned_order = "".join(item["planned_order"] or ()) or "не задан"
                    declared_order = "".join(item["declared_order"] or ()) or "не заявлен"
                    observed_order = "".join(item["observed_order"] or ()) or "не наблюдался"
                    missing = ", ".join(item["missing_modes"]) or "нет"
                    codes = ", ".join(map(reason_text, item["reasons"])) or "нет"
                    lines.append(f"- Повтор {item['repeat']}, порядок по плану {planned_order}, заявленный {declared_order}, "
                                 f"наблюдавшийся {observed_order} — "
                                 f"пропущены {missing}, причины {codes}.")
            for issue in group["reasons"]:
                lines.append(f"- Причина исключения группы — {reason_text(issue)}.")
            for channel in group["controlled"]:
                source = channel["channel"]
                unit = UNITS[source["unit"]]
                lines += [f"Канал {source['scope']} / {unit} / {source['source']} / {source['direction']}.", "",
                          "| Пара | Пригодно | Среднее | Медиана | Мин. | Макс. | SD | Пригодность | Эффект |",
                          "|---|---:|---:|---:|---:|---:|---:|---|---|"]
                for name, result in channel["comparisons"].items():
                    stats = result["summary"] or {}
                    metrics = " | ".join(display(stats.get(k)) for k in
                                         ("mean", "median", "min", "max", "sample_sd"))
                    lines.append(f"| {name} | {result['eligible_pairs']} | {metrics} | "
                                 f"{', '.join(result['suitability'])} | {result['effect']['status']} |")
                lines.append("")
                for name, result in channel["comparisons"].items():
                    counts = ", ".join(f"{key}={value}"
                                       for key, value in result["eligible_planned_order_counts"].items())
                    gaps = ", ".join(f"{int(key):+}={value}" for key, value in result["eligible_planned_slot_gaps"].items())
                    declared_gaps = ", ".join(f"{int(key):+}={value}"
                                              for key, value in result["eligible_planned_declared_slot_gaps"].items())
                    lines.append(f"- {name} — запланировано {display(result['planned_pairs'])}, "
                                 f"пригодно из плана {display(result['eligible_planned_pairs'])}. "
                                 f"Взаимный порядок пригодных плановых пар: {counts}. "
                                 f"Заявленные разности позиций: {declared_gaps or 'нет'}. "
                                 f"Подтверждённые разности позиций: {gaps or 'нет'}.")
                    for order in result["by_order"]:
                        stats = order["summary"] or {}
                        reasons = order["effect"]["reasons"] + order["heterogeneous_fields"]
                        lines.append(f"  - Порядок {''.join(order['order']) or 'неизвестен'}, "
                                     "описание сохранившихся окон — "
                                     f"пригодно {order['eligible_pairs']}, среднее {display(stats.get('mean'))} {unit}, "
                                     f"состояние {order['effect']['status']}, причины {', '.join(reasons) or 'нет'}.")
                    relative = result["relative_difference"]
                    if relative["percent"] is not None:
                        lines.append(f"- {name} — {display(relative['percent'])}% от среднего расхода "
                                     f"{relative['denominator_mode']} в пригодных парах "
                                     f"({display(relative['denominator'])} {unit}).")
                    excluded = [pair for pair in result["pairs"] if not pair["eligible"]]
                    for pair in excluded:
                        lines.append(f"- {name}, повтор {pair['repeat']} — арифметически "
                                     f"{display(pair['arithmetic_difference'])} {unit}. "
                                     f"Исключено по причинам {', '.join(map(reason_text, pair['reasons']))}.")
                    if result["heterogeneous_fields"]:
                        lines.append(f"- {name} — различающиеся записанные поля "
                                     f"{', '.join(result['heterogeneous_fields'])}.")
                    if result["effect"]["reasons"]:
                        lines.append(f"- {name} — {', '.join(result['effect']['reasons'])}.")
                    if result["effect"]["status"] == "same_direction_repeated_in_series":
                        lines.append(f"- {name} — направление повторяется в этой серии. "
                                     "Величина эффекта остаётся неопределённой без согласованного "
                                     "правила сопоставимости разброса и разности.")
                for mode, baseline in channel["within_mode"].items():
                    if (stats := baseline["summary"]) is not None:
                        lines.append(f"- Режим {mode}, n={stats['n']} — среднее {display(stats['mean'])}, "
                                     f"диапазон {display(stats['min'])}…{display(stats['max'])}, "
                                     f"SD {display(stats['sample_sd'])} {unit}.")
                    if baseline["reasons"]:
                        lines.append(f"- Режим {mode} — {', '.join(map(reason_text, baseline['reasons']))}.")
                lines.append("")
            if (daily := group["daily"]) is not None:
                for day in daily["days"]:
                    coverage_status = "полное" if day["coverage_complete"] else "неполное"
                    lines.append(f"- {day['observation_id']} — экран {day['screen_on_s']} с, "
                                 f"слабый сигнал {day['weak_signal_s']} с, "
                                 f"наблюдаемая активность {day['observed_episode_union_s']} с, "
                                 f"покрытие {coverage_status} ({day['coverage_s']} с), "
                                 f"эпизодов {len(day['episodes'])}.")
                    if not day["coverage_complete"]:
                        gaps = ", ".join(f"[{start}, {end})" for start, end in day["coverage_gaps_s"])
                        lines.append(f"  - Данные об эпизодах отсутствуют на интервалах {gaps} с. "
                                     f"Причина — {day['coverage_reason']}.")
                for pair in daily["comparisons"]:
                    lines.append(f"- {pair['comparison']}, повтор {pair['repeat']} — арифметическая разность "
                                 f"уровня {display(pair['arithmetic_level_difference_pp'])} п.п.")
                    if pair["reasons"]:
                        lines.append(f"  - Причины — {', '.join(map(reason_text, pair['reasons']))}.")
                lines += ["", "Причинная принадлежность активности приложению открыта. "
                          "Отсутствие эпизодов относится только к наблюдавшимся интервалам.", ""]
    return "\n".join(lines)


def decimal_output(number):
    if isinstance(number, Decimal):
        return float(format(number, ".12g"))
    raise TypeError(f"Неподдерживаемый тип результата: {type(number)}")


def write_results(report, destination):
    destination.mkdir(parents=True, exist_ok=True)
    (destination / "report.json").write_text(
        json.dumps(report, default=decimal_output, allow_nan=False,
                   ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8", newline="\n")
    (destination / "report.md").write_text(markdown(report), encoding="utf-8", newline="\n")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    for name in ("validate", "analyze"):
        command = commands.add_parser(name)
        command.add_argument("input", type=Path, help="файл JSON или каталог верхнего уровня")
        command.add_argument("--plan", type=Path, help="отдельный план контролируемых окон JSON")
        if name == "analyze":
            command.add_argument("--output", type=Path, required=True)
    args = parser.parse_args(argv)
    try:
        plan = load_plan(args.plan) if args.plan is not None else None
        series = load_series(args.input, plan_path=args.plan)
    except InputError as error:
        print(f"Ошибка входа: {error}", file=sys.stderr)
        return 2
    try:
        if args.command == "analyze":
            location = args.input.resolve()
            destination = args.output.resolve()
            if (destination == location or
                    any(destination / name in {location, args.plan.resolve() if args.plan else None}
                        for name in ("report.json", "report.md"))):
                raise OSError("каталог результатов должен сохранять все входные файлы")
            write_results(analyze(series, plan), args.output)
    except (OSError, ArithmeticError) as error:
        print(f"Ошибка расчёта или вывода: {error}", file=sys.stderr)
        return 1
    count = sum(len(item["observations"]) for item in series)
    print(f"{args.command}: серий {len(series)}, наблюдений {count}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
