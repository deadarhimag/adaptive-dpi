"""Synthetic controls for the energy-plan extension."""

from decimal import Decimal
import json
from pathlib import Path
import re
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest

ENERGY = Path(__file__).resolve().parents[1] / "energy-evidence"
sys.path.insert(0, str(ENERGY))
from energy_analysis import analyze
from energy_input import InputError, load_plan


def observation(repeat, mode, order, charge, *, duration=60, temperature=23, useful_bytes=0,
                units=("mAh",), group="controlled"):
    start = repeat * 1000 + order.index(mode) * 200
    readings = [{"source": "synthetic-meter", "scope": "device", "unit": unit, "direction": "start_minus_end",
                 "start": 80, "end": None if charge is None else 80 - charge,
                 "resolution": 1, "uncertainty": 0,
                 "missing_reason": "synthetic-meter-end-missing" if charge is None else None}
                for unit in units]
    return {
        "observation_id": f"{group}-{repeat}-{mode}", "profile_id": "synthetic-profile", "android_version": "synthetic",
        "revision": "0" * 40, "build_id": "synthetic-build", "app_version": "synthetic",
        "scenario": "active" if useful_bytes else "idle", "workload_id": "synthetic-work",
        "mode": mode, "group_id": group, "repeat": repeat, "sequence": list(order),
        "interval": {"start_s": start, "end_s": start + duration, "duration_s": duration, "continuous": True,
                     "kind": "battery_window"},
        "conditions": {"screen_on_s": 0, "brightness_pct": None, "charging": "off", "temperature_c": temperature,
                       "initial_level_pct": 80, "warmup_s": 0, "warmup_profile": "synthetic",
                       "power_saving": False, "network": "synthetic-network", "signal": "synthetic-signal",
                       "other_activity": "none"},
        "work": {"useful_bytes": useful_bytes, "completed": True, "errors": 0, "interruptions": 0,
                 "first_byte_ms": 1, "probe_bytes": 0},
        "measurements": readings, "resources": None, "daily": None,
        "limitations": {"missing": [{"field": field, "reason": "synthetic-not-observed"}
                                    for field in ("conditions.brightness_pct", "resources")],
                        "noncomparable": [], "carryover": None},
    }


def repeat(number, order, charges=(10, 13, 16), **kwargs):
    return [observation(number, mode, order, charge, **kwargs) for mode, charge in zip("ABC", charges)]


def series(observations):
    return {"schema_version": 1, "series_id": "sample-series", "synthetic": True,
            "timeline": {"id": "synthetic-clock", "kind": "relative", "origin": None}, "observations": observations}


def group_plan(*orders):
    return {"duration_s": 60, "repeats": {number: list(order) for number, order in enumerate(orders, 1)}}


def report(observations, *orders):
    plan = {"sample-series": {"controlled": group_plan(*orders)}} if orders else None
    return analyze([series(observations)], plan)


def comparisons(result, unit="mAh"):
    group = result["series"][0]["groups"][0]
    return next(channel["comparisons"] for channel in group["controlled"] if channel["channel"]["unit"] == unit)


class PlannedEnergyEvidenceTest(unittest.TestCase):
    def test_roster_keeps_absent_series_group_repeat_and_single_side(self):
        plan = {"absent-series": {"absent-group": group_plan("ABC")},
                "sample-series": {"absent-group": group_plan("ABC"),
                                  "controlled": group_plan("ABC", "CBA", "ABC")}}
        result = analyze([series(repeat(1, "ABC") + repeat(2, "CBA")[:-1])], plan)
        absent, observed = result["series"]
        self.assertTrue(absent["observations_missing"])
        self.assertEqual(absent["groups"][0]["window_roster"][0]["missing_modes"], list("ABC"))
        self.assertEqual(observed["groups"][0]["window_roster"][0]["missing_modes"], list("ABC"))
        group = observed["groups"][1]
        self.assertEqual([row["missing_modes"] for row in group["window_roster"]], [[], ["C"], list("ABC")])
        partial = group["window_roster"][1]
        self.assertEqual((partial["planned_order"], partial["declared_order"], partial["observed_order"]),
                         (list("CBA"), list("CBA"), list("BA")))
        ba, ca = (group["controlled"][0]["comparisons"][key] for key in ("B-A", "C-A"))
        self.assertEqual((ba["eligible_planned_pairs"], ca["eligible_planned_pairs"], ca["planned_pairs"]), (2, 1, 3))
        self.assertEqual(ba["eligible_planned_slot_gaps"], {-1: 1, 1: 1})
        self.assertIn("planned_pair_coverage_incomplete", ca["effect"]["reasons"])
        self.assertEqual(ca["effect"]["status"], "uncertain")

    def test_incomparable_pair_preserves_summary_but_leaves_plan_uncertain(self):
        third = repeat(3, "ABC", (10, 13, 30))
        third[2]["conditions"]["temperature_c"] = 24
        data = repeat(1, "ABC") + repeat(2, "CBA") + third
        result = comparisons(report(data, "ABC", "CBA", "ABC"))
        contrast = result["C-A"]

        self.assertEqual(contrast["planned_pairs"], 3)
        self.assertEqual(contrast["eligible_planned_pairs"], 2)
        self.assertEqual(contrast["eligible_planned_slot_gaps"], {-2: 1, 2: 1})
        self.assertEqual(contrast["exclusions_by_reason"], {"conditions.temperature_c": 1})
        self.assertEqual([(pair["repeat"], pair["arithmetic_difference"], pair["eligible"])
                          for pair in contrast["pairs"]], [(1, 6, True), (2, 6, True), (3, 20, False)])
        self.assertEqual(contrast["summary"]["n"], 2)
        self.assertEqual(contrast["summary"]["mean"], 6)
        self.assertEqual(contrast["summary"]["sample_sd"], 0)
        self.assertEqual(contrast["effect"]["status"], "uncertain")
        self.assertEqual(contrast["effect"]["reasons"], ["planned_pair_coverage_incomplete"])

        unaffected = result["B-A"]
        self.assertEqual(unaffected["eligible_planned_pairs"], 3)
        self.assertEqual(unaffected["summary"]["mean"], 3)


    def test_order_reversal_and_asymmetric_gaps_are_checked_per_contrast(self):
        same_side = comparisons(report(repeat(1, "ABC") + repeat(2, "ACB"), "ABC", "ACB"))
        for name in ("B-A", "C-A"):
            self.assertIn("order_sensitivity_unassessed", same_side[name]["effect"]["reasons"])
        self.assertEqual(same_side["C-B"]["eligible_planned_slot_gaps"], {-1: 1, 1: 1})
        asymmetric = comparisons(report(repeat(1, "ABC") + repeat(2, "BCA"), "ABC", "BCA"))["C-A"]
        self.assertEqual(asymmetric["eligible_planned_slot_gaps"], {-1: 1, 2: 1})
        self.assertIn("order_slot_gaps_unbalanced", asymmetric["effect"]["reasons"])
        self.assertEqual(asymmetric["effect"]["status"], "uncertain")

    def test_missing_intermediate_window_does_not_confirm_declared_slot_gap(self):
        first, middle, last = repeat(1, "ABC")
        reverse = repeat(2, "CBA")
        result = comparisons(report([first, last, *reverse], "ABC", "CBA"))["C-A"]
        self.assertEqual(result["eligible_planned_pairs"], 2)
        self.assertEqual(result["pairs"][0]["arithmetic_difference"], 6)
        self.assertEqual(result["eligible_planned_declared_slot_gaps"], {-2: 1, 2: 1})
        self.assertEqual(result["eligible_planned_slot_gaps"], {-2: 1})
        self.assertIn("observed_slot_gap_unconfirmed", result["effect"]["reasons"])
        self.assertEqual(result["effect"]["status"], "uncertain")

        middle["measurements"][0].update(end=None, missing_reason="synthetic-end-missing")
        result = comparisons(report([first, middle, last, *reverse], "ABC", "CBA"))["C-A"]
        self.assertEqual(result["eligible_planned_slot_gaps"], {-2: 1, 2: 1})

    def test_sign_change_and_absent_plan_keep_effect_uncertain(self):
        data = repeat(1, "ABC") + repeat(2, "CBA", (10, 13, 3))
        result = comparisons(report(data, "ABC", "CBA"))["C-A"]
        self.assertEqual([row["summary"]["mean"] for row in result["by_order"]], [6, -7])
        self.assertEqual(result["effect"]["status"], "uncertain")
        self.assertIn("different_signs", result["effect"]["reasons"])
        legacy = comparisons(report(repeat(1, "ABC") + repeat(2, "CBA")))["C-A"]
        self.assertIsNone(legacy["planned_pairs"])
        self.assertIn("plan_unavailable", legacy["effect"]["reasons"])
        self.assertEqual(legacy["effect"]["status"], "uncertain")

    def test_same_sign_with_large_dispersion_remains_uncertain(self):
        # ER-01b: четыре полных повтора с одинаковой нагрузкой и обратным порядком.
        orders = ("BCA", "ACB", "BCA", "ACB")
        charges_abc = ((38, 40, 39), (40, 42, 41), (42, 44, 43), (40, 42, 57))
        duration = 900
        observations = []
        for number, (order, charges) in enumerate(zip(orders, charges_abc), 1):
            windows = repeat(number, order, charges, duration=duration, temperature=26, useful_bytes=64 * 2**20)
            for window, charge in zip(windows, charges):
                start = number * 5000 + order.index(window["mode"]) * 1500
                window["interval"].update(start_s=start, end_s=start + duration)
                window["work"]["first_byte_ms"] = 37
                window["measurements"][0].update(start=600, end=600 - charge, resolution=Decimal("0.04"),
                                                 uncertainty=Decimal("0.06"))
            observations.extend(windows)

        planned = group_plan(*orders)
        planned["duration_s"] = duration
        result = analyze([series(observations)], {"sample-series": {"controlled": planned}})
        contrast = comparisons(result)["C-A"]

        self.assertEqual(contrast["suitability"], ["suitable"])
        self.assertEqual(contrast["planned_pairs"], 4)
        self.assertEqual(contrast["eligible_planned_pairs"], 4)
        self.assertEqual(contrast["eligible_planned_slot_gaps"], {-1: 2, 1: 2})
        self.assertEqual([pair["arithmetic_difference"] for pair in contrast["pairs"]], [1, 1, 1, 17])
        self.assertEqual(contrast["summary"]["mean"], 5)
        self.assertEqual(contrast["summary"]["sample_sd"], 8)
        effect = contrast["effect"]
        self.assertTrue(effect["source_distinguishable_in_all_eligible_pairs"])
        self.assertEqual(effect["status"], "uncertain")
        self.assertEqual(effect["reasons"], ["sample_sd_at_least_absolute_mean"])


    def test_recorded_heterogeneity_suppresses_pooled_and_within_order_summaries(self):
        data = repeat(1, "ABC", useful_bytes=100) + repeat(2, "ABC", temperature=24, useful_bytes=200)
        result = comparisons(report(data, "ABC", "ABC"))["C-A"]
        self.assertEqual([pair["arithmetic_difference"] for pair in result["pairs"]], [6, 6])
        self.assertEqual(result["heterogeneous_fields"], ["conditions.temperature_c", "work.useful_bytes"])
        self.assertNotIn("suitable", result["suitability"])
        self.assertIsNone(result["summary"])
        self.assertIsNone(result["by_order"][0]["summary"])
        self.assertEqual(result["normalized_summaries"], {})
        self.assertIsNone(result["relative_difference"]["percent"])

    def test_duration_and_declared_order_gate_remove_pairs(self):
        mixed = repeat(1, "ABC") + repeat(2, "CBA", duration=120)
        result = comparisons(report(mixed, "ABC", "ABC"))["C-A"]
        self.assertEqual(result["eligible_pairs"], 0)
        codes = result["exclusions_by_reason"]
        self.assertIn("mixed_group.interval.duration_s", codes)
        self.assertIn("duration_differs_from_plan", codes)
        self.assertIn("declared_order_differs_from_plan", codes)
        wrong_plan = report(repeat(1, "ABC") + repeat(2, "CBA"), "ABC", "ABC")
        a = wrong_plan["series"][0]["groups"][0]["controlled"][0]["within_mode"]["A"]
        self.assertEqual(a["summary"]["n"], 1)
        self.assertIn("declared_order_differs_from_plan", [item["code"] for item in a["observations"][1]["reasons"]])

    def test_units_and_existing_uncertainty_boundary_remain_distinct(self):
        kwargs = {"units": ("mAh", "mWh", "pp")}
        data = repeat(1, "ABC", (10, 13, 12), **kwargs) + repeat(2, "CBA", (10, 13, 12), **kwargs)
        result = report(data, "ABC", "CBA")
        for unit, normal in (("mAh", {"average_current_mA", "charge_mAh_per_GiB"}), ("mWh", {"average_power_mW"}),
                             ("pp", {"level_change_pp_per_hour"})):
            with self.subTest(unit=unit):
                comparison = comparisons(result, unit)["C-A"]
                self.assertEqual(set(comparison["normalized_summaries"]), normal)
                if unit == "mAh":
                    self.assertIsNone(comparison["normalized_summaries"]["charge_mAh_per_GiB"])
                self.assertIn("difference_within_source_resolution_and_uncertainty", comparison["effect"]["reasons"])
                self.assertEqual(comparison["effect"]["status"], "uncertain")

    def test_cli_excludes_plan_file_and_preserves_missing_reason_without_delta(self):
        with TemporaryDirectory() as temp:
            root = Path(temp)
            inputs = root / "input"
            inputs.mkdir()
            observations = repeat(1, "ABC", (10, 13, None))
            (inputs / "observations.json").write_text(json.dumps(series(observations)), encoding="utf-8")
            plan = {"series": [{"series_id": "sample-series",
                                "groups": [{"group_id": "controlled", "duration_s": 60,
                                            "repeats": [{"repeat": 1, "sequence": list("ABC")},
                                                        {"repeat": 2, "sequence": list("CBA")}]}]}]}
            plan_path = inputs / "plan.json"
            plan_path.write_text(json.dumps(plan), encoding="utf-8")
            output = root / "result"
            result = subprocess.run([sys.executable, "-B", str(ENERGY / "energy_analysis.py"), "analyze",
                                     str(inputs), "--plan", str(plan_path), "--output", str(output)],
                                    capture_output=True)
            self.assertEqual(result.returncode, 0, result.stderr.decode("utf-8", errors="replace"))
            reports = json.loads((output / "report.json").read_text(encoding="utf-8"))
            contrast = comparisons(reports)["C-A"]
            self.assertIsNone(contrast["pairs"][0]["arithmetic_difference"])
            rendered = (output / "report.md").read_text(encoding="utf-8")
            self.assertIn("C.measurement.end (synthetic-meter-end-missing)", rendered)
            self.assertIn("C.observation_missing", rendered)
            self.assertEqual(contrast["planned_pairs"], 2)
            self.assertEqual(load_plan(plan_path)["sample-series"]["controlled"]["duration_s"], 60)
            plan["series"][0]["groups"][0]["repeats"][1]["repeat"] = 1
            plan_path.write_text(json.dumps(plan), encoding="utf-8")
            with self.assertRaises(InputError):
                load_plan(plan_path)

    def test_cli_reports_both_gaps_for_single_daily_observation(self):
        day = observation(1, "C", "C", 19, duration=86400, units=("pp",), group="daily")
        day["scenario"] = "daily"
        day["interval"].update(start_s=0, end_s=86400)
        reason = "synthetic-episode-recorder-unavailable"
        day["daily"] = {
            "weak_signal_s": 120,
            "coverage": [{"start_s": 120, "end_s": 600}, {"start_s": 900, "end_s": 86400}],
            "missing_reason": reason,
            "episodes": [],
        }
        expected_gaps = [[0, 120], [600, 900]]
        expected_coverage_s = 85980
        with TemporaryDirectory() as temp:
            root = Path(temp)
            input_path = root / "two-gaps.json"
            input_path.write_text(json.dumps(series([day])), encoding="utf-8")
            output = root / "result"
            result = subprocess.run([sys.executable, "-B", "-X", "utf8", str(ENERGY / "energy_analysis.py"),
                                     "analyze", str(input_path), "--output", str(output)], capture_output=True)
            self.assertEqual(result.returncode, 0, result.stderr.decode("utf-8", errors="replace"))
            reports = json.loads((output / "report.json").read_text(encoding="utf-8"))
            daily = reports["series"][0]["groups"][0]["daily"]
            self.assertEqual(daily["comparisons"], [])
            recorded, = daily["days"]
            self.assertEqual(recorded["observation_id"], day["observation_id"])
            self.assertIs(recorded["coverage_complete"], False)
            self.assertEqual(recorded["coverage_s"], expected_coverage_s)
            self.assertEqual(recorded["coverage_gaps_s"], expected_gaps)
            self.assertEqual(recorded["coverage_reason"], reason)
            self.assertEqual(recorded["episodes"], [])
            self.assertIs(recorded["absence_applies_to_observed_intervals_only"], True)

            rendered = (output / "report.md").read_text(encoding="utf-8")
            gaps = ", ".join(f"[{start}, {end})" for start, end in expected_gaps)
            self.assertEqual(re.findall(r"\[\s*\d+\s*,\s*\d+\s*\)", rendered),
                             [f"[{start}, {end})" for start, end in expected_gaps])
            day_line = next(line for line in rendered.splitlines()
                            if line.startswith(f"- {day['observation_id']} — "))
            self.assertIn(f"покрытие неполное ({expected_coverage_s} с), эпизодов 0.", day_line)
            self.assertIn(f"{day_line}\n  - Данные об эпизодах отсутствуют на интервалах {gaps} с. "
                          f"Причина — {reason}.", rendered)
            self.assertEqual(rendered.count(reason), 1)
            self.assertIn("Отсутствие эпизодов относится только к наблюдавшимся интервалам.", rendered)
            self.assertNotRegex(rendered, r"(?m)^\s*-\s*[ABC][-−][ABC]\b")
            self.assertNotIn("арифметическая разность уровня", rendered)

    def test_daily_profile_mismatch_suppresses_arithmetic_level_difference(self):
        # Суточная пара П12: 35 и 47 п.п. за два полных окна.
        duration = 86400
        days = []
        for index, (mode, drop) in enumerate((("A", 35), ("C", 47))):
            day = observation(1, mode, "AC", drop, duration=duration, units=("pp",), group="daily")
            day["scenario"] = "daily"
            start, end = index * duration, (index + 1) * duration
            day["interval"].update(start_s=start, end_s=end)
            day["daily"] = {"weak_signal_s": 1200, "coverage": [{"start_s": start, "end_s": end}],
                            "missing_reason": None, "episodes": []}
            days.append(day)

        for profile, delta, fields, status in (
            ("synthetic-profile", 12, [], "suitable"),
            ("other-synthetic-profile", None, ["profile_id"], "incomparable"),
        ):
            with self.subTest(profile=profile):
                comparison_day = {**days[1], "profile_id": profile}
                result = analyze([series([days[0], comparison_day])])
                pair, = result["series"][0]["groups"][0]["daily"]["comparisons"]
                self.assertEqual(pair["comparison"], "C-A")
                self.assertEqual(pair["arithmetic_level_difference_pp"], delta)
                self.assertEqual(pair["suitability"], [status])
                self.assertEqual(pair["different_conditions"], fields)
                self.assertEqual(pair["reasons"], [{"status": status, "code": field} for field in fields])
                self.assertEqual(pair["causal_product_conclusion"], "unavailable")

    def test_cli_keeps_idle_and_active_plan_groups_separate(self):
        orders = {"idle": ("ABC", "CBA"), "active": ("BCA", "ACB")}
        idle = repeat(1, "ABC", (10, 11, 13), group="idle") + repeat(2, "CBA", (10, 11, 13), group="idle")
        active = repeat(1, "BCA", useful_bytes=2**29, group="active") + repeat(
            2, "ACB", useful_bytes=2**29, group="active")
        for window in active:
            window["interval"]["start_s"] += 5000
            window["interval"]["end_s"] += 5000
        groups = [{"group_id": name, "duration_s": 60,
                   "repeats": [{"repeat": number, "sequence": list(order)}
                               for number, order in enumerate(sequence, 1)]}
                  for name, sequence in orders.items()]
        plan = {"series": [{"series_id": "sample-series", "groups": groups}]}

        with TemporaryDirectory() as temp:
            root = Path(temp)
            observations = root / "observations.json"
            observations.write_text(json.dumps(series(idle + active)), encoding="utf-8")
            plan_path = root / "plan.json"
            plan_path.write_text(json.dumps(plan), encoding="utf-8")
            output = root / "result"
            process = subprocess.run([sys.executable, "-B", "-X", "utf8", str(ENERGY / "energy_analysis.py"),
                                      "analyze", str(observations), "--plan", str(plan_path),
                                      "--output", str(output)], capture_output=True)
            self.assertEqual(process.returncode, 0, process.stderr.decode("utf-8", errors="replace"))
            report = json.loads((output / "report.json").read_text(encoding="utf-8"))

        recorded, = report["series"]
        result = {group["group_id"]: group for group in recorded["groups"]}
        self.assertEqual(len(recorded["groups"]), 2)
        self.assertEqual(set(result), {"idle", "active"})
        for name, delta, volume_delta, offsets in (
            ("idle", 3, None, {"-2": 1, "2": 1}),
            ("active", 6, 12, {"-1": 1, "1": 1}),
        ):
            with self.subTest(group=name):
                group = result[name]
                self.assertEqual(group["scenarios"], [name])
                self.assertEqual(group["observation_count"], 6)
                self.assertEqual(group["controlled_repeat_count"], 2)
                channel, = group["controlled"]
                contrast = channel["comparisons"]["C-A"]
                self.assertEqual(contrast["planned_pairs"], 2)
                self.assertEqual(contrast["eligible_planned_pairs"], 2)
                self.assertEqual(contrast["eligible_planned_slot_gaps"], offsets)
                self.assertEqual([(pair["repeat"], pair["observations"]) for pair in contrast["pairs"]],
                                 [(number, {"A": f"{name}-{number}-A", "C": f"{name}-{number}-C"})
                                  for number in (1, 2)])
                self.assertEqual(contrast["summary"]["mean"], delta)
                per_volume = contrast["normalized_summaries"]["charge_mAh_per_GiB"]
                if volume_delta is None:
                    self.assertIsNone(per_volume)
                else:
                    self.assertEqual((per_volume["n"], per_volume["mean"]), (2, volume_delta))

    def test_cli_keeps_controlled_pairs_when_daily_observation_shares_group(self):
        orders = ("ABC", "CBA")
        controlled = repeat(1, orders[0]) + repeat(2, orders[1])
        plan = {"series": [{"series_id": "sample-series", "groups": [{
            "group_id": "controlled", "duration_s": 60,
            "repeats": [{"repeat": number, "sequence": list(order)} for number, order in enumerate(orders, 1)],
        }]}]}

        day = observation(3, "C", "C", 70, duration=86400, units=("pp",), group="controlled")
        day["scenario"] = "daily"
        day["interval"].update(start_s=10000, end_s=96400)
        episode = {"start_s": 16000, "end_s": 59200, "screen_on": False, "charging": False,
                   "context": "synthetic-long-background-cycle", "attribution": "app_hypothesis"}
        day["daily"] = {"weak_signal_s": 36000, "coverage": [{"start_s": 10000, "end_s": 95200}],
                        "missing_reason": "synthetic-recorder-stopped", "episodes": [episode]}

        with TemporaryDirectory() as temp:
            root = Path(temp)
            plan_path = root / "plan.json"
            plan_path.write_text(json.dumps(plan), encoding="utf-8")
            reports = []
            for name, windows in (("baseline", controlled), ("mixed", [*controlled, day])):
                input_path = root / f"{name}.json"
                input_path.write_text(json.dumps(series(windows)), encoding="utf-8")
                output = root / name
                process = subprocess.run([sys.executable, "-B", "-X", "utf8", str(ENERGY / "energy_analysis.py"),
                                          "analyze", str(input_path), "--plan", str(plan_path),
                                          "--output", str(output)], capture_output=True)
                self.assertEqual(process.returncode, 0, process.stderr.decode("utf-8", errors="replace"))
                reports.append((json.loads((output / "report.json").read_text(encoding="utf-8")),
                                (output / "report.md").read_text(encoding="utf-8")))

        (baseline_report, baseline_md), (combined_report, combined_md) = reports
        before, = baseline_report["series"][0]["groups"]
        after, = combined_report["series"][0]["groups"]
        self.assertIsNone(before["daily"])
        self.assertEqual((before["observation_count"], after["observation_count"]), (6, 7))
        self.assertEqual(after["scenarios"], ["daily", "idle"])
        self.assertEqual(after["daily"]["comparisons"], [])
        recorded, = after["daily"]["days"]
        self.assertEqual(recorded["observation_id"], day["observation_id"])
        self.assertEqual(recorded["episodes"], [dict(episode, duration_s=43200, gap_since_prior_activity_s=None)])
        self.assertEqual(recorded["observed_episode_union_s"], 43200)
        self.assertEqual(recorded["activity_intervals_s"], [[16000, 59200]])
        self.assertEqual(recorded["attribution"], "unconfirmed")
        self.assertIs(recorded["coverage_complete"], False)
        self.assertEqual(recorded["coverage_s"], 85200)
        self.assertEqual(recorded["coverage_gaps_s"], [[95200, 96400]])
        self.assertEqual(recorded["coverage_reason"], day["daily"]["missing_reason"])
        self.assertIs(recorded["absence_applies_to_observed_intervals_only"], True)
        self.assertIn("наблюдаемая активность 43200 с, покрытие неполное (85200 с), эпизодов 1.", combined_md)
        self.assertIn("[95200, 96400)", combined_md)

        channel, = before["controlled"]
        contrasts = channel["comparisons"]
        self.assertEqual(set(contrasts), {"B-A", "C-B", "C-A"})
        for name, contrast in contrasts.items():
            self.assertEqual((contrast["planned_pairs"], contrast["eligible_planned_pairs"],
                              contrast["eligible_pairs"]), (2, 2, 2), name)
            self.assertEqual(contrast["summary"]["mean"], 6 if name == "C-A" else 3, name)
            self.assertEqual(contrast["effect"]["status"], "same_direction_repeated_in_series", name)
        acceptance = {"threshold": "absent", "assessment": "not_performed", "conclusion": "insufficient_basis"}
        self.assertEqual(baseline_report["product_acceptance"], acceptance)
        self.assertEqual(combined_report["product_acceptance"], acceptance)
        self.assertEqual([entry for entry in after["observations"] if entry["observation_id"] != day["observation_id"]],
                         before["observations"])
        self.assertEqual((before["controlled_repeat_count"], after["controlled_repeat_count"]), (2, 2),
                         "daily counted as a controlled repeat")
        self.assertEqual(after["window_roster"], before["window_roster"])

        mixed_channel, = after["controlled"]
        mixed_pair_counts = {name: contrast["eligible_pairs"] for name, contrast in mixed_channel["comparisons"].items()}
        self.assertEqual(mixed_pair_counts, {"B-A": 2, "C-B": 2, "C-A": 2}, after["reasons"])
        self.assertEqual(after["controlled"], before["controlled"])
        for field in ("group_id", "planned_duration_s", "reasons", "product_acceptance"):
            self.assertEqual(after[field], before[field], field)
        heading = "Канал "
        before_section = baseline_md[baseline_md.index(heading):].strip()
        after_section = combined_md[combined_md.index(heading):combined_md.index("- " + day["observation_id"])].strip()
        self.assertEqual(before_section, after_section)
