import contextlib
import io
import json
import tempfile
from pathlib import Path
import unittest

from src import data_report as report


def observation(day="2026-08-01", dam="Dam", capacity="100", reserve="25", fill="25"):
    return dict(zip(report.COLUMNS, (day, dam, capacity, reserve, fill)))


class ReportTests(unittest.TestCase):
    def test_coverage(self):
        result = report.coverage_by_dam([observation(dam="Z"), observation(dam="A")])
        self.assertEqual(list(result), ["A", "Z"])
        self.assertEqual(result["A"]["rows"], 1)
        self.assertEqual(report.coverage_by_dam([]), {})

    def test_gaps_across_months(self):
        rows = [observation("2026-09-02"), observation("2026-08-31"), observation(dam="Other")]
        self.assertEqual(report.gaps_by_dam(rows), {"Dam": 1, "Other": 0})
        self.assertEqual(report.gaps_by_dam([]), {})

    def test_stats_exclude_missing_and_include_zero(self):
        rows = [observation(reserve=""), observation(reserve="0"), observation(reserve="30")]
        self.assertEqual(report.measurement_stats(rows)["reserve_mm3"],
                         {"count": 2, "min": 0, "max": 30, "mean": 15, "median": 15, "population_stddev": 15})
        self.assertIsNone(report.measurement_stats([])["fill_rate"]["mean"])

    def test_exceedances_preserve_observations(self):
        row = observation(reserve="110", fill="110")
        self.assertEqual(report.exceedances([row])[0]["reasons"],
                         ["reserve_above_capacity", "fill_above_100"])
        self.assertEqual(row["reserve_mm3"], "110")
        self.assertEqual(report.exceedances([observation(reserve="100", fill="100")]), [])
        self.assertEqual(report.exceedances([observation(capacity="", fill="")]), [])

    def test_monthly_stats_separate_years_and_dams(self):
        rows = [observation("2027-08-01"), observation("2026-08-02", reserve=""),
                observation("2026-08-01"), observation(dam="Other")]
        result = report.monthly_stats(rows)
        self.assertEqual([(item["dam"], item["month"], item["rows"]) for item in result],
                         [("Dam", "2026-08", 2), ("Dam", "2027-08", 1), ("Other", "2026-08", 1)])
        self.assertEqual(result[0]["measurements"]["reserve_mm3"]["count"], 1)

    def test_cli_reports_valid_files_after_invalid_input(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "data.csv"
            path.write_text(",".join(report.COLUMNS) + "\n2026-08-01,Dam,100,25,25\n")
            output, errors = io.StringIO(), io.StringIO()
            with contextlib.redirect_stdout(output), contextlib.redirect_stderr(errors):
                status = report.main([str(path.with_name("absent.csv")), str(path)])
            self.assertEqual(status, 1)
            self.assertIn("absent.csv", errors.getvalue())
            self.assertEqual(json.loads(output.getvalue())["summary"]["rows"], 1)
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(report.main([str(path)]), 0)

    def test_cli_dam_filter_and_unknown_name(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "data.csv"
            path.write_text(",".join(report.COLUMNS) +
                            "\n2026-08-01,Dam,100,25,25\n2026-08-01,Other,100,50,50\n")
            output = io.StringIO()
            with contextlib.redirect_stdout(output):
                self.assertEqual(report.main([str(path), "--dam", "Other"]), 0)
            self.assertEqual(list(json.loads(output.getvalue())["coverage_by_dam"]), ["Other"])
            with contextlib.redirect_stderr(io.StringIO()), contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(report.main([str(path), "--dam", "Unknown"]), 1)
                with path.open("a") as stream:
                    stream.write("invalid,Dam,100,25,25\n")
                self.assertEqual(report.main([str(path), "--dam", "Other"]), 1)

    def test_cli_date_bounds(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "data.csv"
            path.write_text(",".join(report.COLUMNS) +
                            "\n2026-08-01,Dam,100,25,25\n2026-08-02,Dam,100,50,50\n")
            output = io.StringIO()
            with contextlib.redirect_stdout(output):
                self.assertEqual(report.main([str(path), "--start", "2026-08-02",
                                              "--end", "2026-08-02"]), 0)
            self.assertEqual(json.loads(output.getvalue())["summary"]["rows"], 1)
            with contextlib.redirect_stderr(io.StringIO()):
                self.assertEqual(report.main([str(path), "--end", "2026-07-31"]), 1)
                with self.assertRaises(SystemExit):
                    report.main([str(path), "--start", "2026-08-02", "--end", "2026-08-01"])

    def test_gap_intervals_handle_leap_day_and_unsorted_rows(self):
        rows = [observation("2024-03-01"), observation("2024-02-28"), observation(dam="Other")]
        self.assertEqual(report.gap_intervals(rows),
                         [{"dam": "Dam", "start": "2024-02-29", "end": "2024-02-29", "days": 1}])
        self.assertEqual(report.gap_intervals([]), [])

    def test_completeness_keeps_zero_and_separates_dams(self):
        rows = [observation(reserve=""), observation(reserve="0"), observation(dam="Other")]
        result = report.completeness_by_dam(rows)
        self.assertEqual(result["Dam"]["reserve_mm3"],
                         {"present": 1, "missing": 1, "percent_present": 50})
        self.assertEqual(result["Other"]["reserve_mm3"]["percent_present"], 100)
        self.assertEqual(report.completeness_by_dam([]), {})

    def test_latest_does_not_backfill_missing_measurements(self):
        rows = [observation("2026-08-02", reserve=""), observation("2026-08-01"),
                observation(dam="Other", reserve="0")]
        result = report.latest_by_dam(rows)
        self.assertEqual(result["Dam"]["date"], "2026-08-02")
        self.assertIsNone(result["Dam"]["reserve_mm3"])
        self.assertEqual(result["Other"]["reserve_mm3"], 0)
        self.assertEqual(report.latest_by_dam([]), {})

    def test_reserve_changes_use_elapsed_days_and_skip_missing(self):
        rows = [observation("2026-08-04", reserve="10"), observation("2026-08-02", reserve=""),
                observation("2026-08-01", reserve="25"), observation(dam="Other")]
        self.assertEqual(report.reserve_changes(rows),
                         [{"dam": "Dam", "start": "2026-08-01", "end": "2026-08-04",
                           "days": 3, "change_mm3": -15, "change_mm3_per_day": -5}])
        self.assertEqual(report.reserve_changes([]), [])

    def test_capacity_changes_compare_available_numeric_values(self):
        rows = [observation("2026-08-04", capacity="120"), observation("2026-08-03", capacity=""),
                observation("2026-08-02", capacity="100.0"), observation("2026-08-01"),
                observation(dam="Other", capacity="200")]
        self.assertEqual(report.capacity_changes(rows),
                         [{"dam": "Dam", "start": "2026-08-02", "end": "2026-08-04",
                           "previous_mm3": 100, "current_mm3": 120}])
        self.assertEqual(report.capacity_changes([]), [])

    def test_annual_stats_do_not_average_monthly_means(self):
        rows = [observation("2026-08-01", reserve="0"), observation("2026-08-02", reserve="0"),
                observation("2026-09-01", reserve="90"), observation("2027-01-01"),
                observation(dam="Other")]
        result = report.annual_stats(rows)
        self.assertEqual([(r["dam"], r["year"]) for r in result],
                         [("Dam", "2026"), ("Dam", "2027"), ("Other", "2026")])
        self.assertEqual(result[0]["measurements"]["reserve_mm3"]["mean"], 30)
        self.assertEqual(report.annual_stats([]), [])

    def test_period_measurements_separate_dams_and_missing_values(self):
        rows = [observation(reserve="0"), observation(reserve="10"), observation(reserve=""),
                observation(dam="Other", reserve="90")]
        result = report.measurements_by_dam(rows)
        self.assertEqual(result["Dam"]["reserve_mm3"], {"count": 2, "min": 0, "max": 10, "mean": 5, "median": 5, "population_stddev": 5})
        self.assertEqual(result["Other"]["reserve_mm3"]["mean"], 90)
        self.assertEqual(report.measurements_by_dam([]), {})

    def test_fill_changes_use_points_and_skip_missing(self):
        rows = [observation("2026-08-04", fill="0"), observation("2026-08-02", fill=""),
                observation("2026-08-01", fill="30"), observation(dam="Other")]
        expected = [{"dam": "Dam", "start": "2026-08-01", "end": "2026-08-04",
                     "days": 3, "change_percentage_points": -30,
                     "change_percentage_points_per_day": -10}]
        self.assertEqual(report.build_report(rows)["fill_rate_changes"], expected)
        self.assertEqual(report.fill_rate_changes([]), [])

    def test_earliest_preserves_missing_values_and_zero(self):
        rows = [observation("2026-08-02"), observation("2026-08-01", reserve=""),
                observation(dam="Other", reserve="0")]
        result = report.build_report(rows)["earliest_by_dam"]
        self.assertEqual(list(result), ["Dam", "Other"])
        self.assertEqual(result["Dam"]["date"], "2026-08-01")
        self.assertIsNone(result["Dam"]["reserve_mm3"])
        self.assertEqual(result["Other"]["reserve_mm3"], 0)
        self.assertEqual(report.earliest_by_dam([]), {})

    def test_cli_selection_bounds_apply_to_observations_and_changes(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "data.csv"
            path.write_text(",".join(report.COLUMNS) +
                            "\n2026-08-01,Dam,100,25,25\n2026-08-02,Dam,100,50,50\n"
                            "2026-08-03,Dam,100,75,75\n2026-08-02,Other,100,10,10\n")
            for bounds, expected_dates in [
                (["--start", "2026-08-02"], ("2026-08-02", "2026-08-03")),
                (["--end", "2026-08-02"], ("2026-08-01", "2026-08-02")),
                (["--start", "2026-08-02", "--end", "2026-08-02"],
                 ("2026-08-02", "2026-08-02")),
            ]:
                with self.subTest(bounds=bounds):
                    output = io.StringIO()
                    with contextlib.redirect_stdout(output):
                        self.assertEqual(report.main([str(path), "--dam", "Dam", *bounds]), 0)
                    result = json.loads(output.getvalue())
                    self.assertEqual(list(result["earliest_by_dam"]), ["Dam"])
                    self.assertEqual(result["earliest_by_dam"]["Dam"]["date"], expected_dates[0])
                    self.assertEqual(result["latest_by_dam"]["Dam"]["date"], expected_dates[1])
                    for key in ("reserve_changes", "fill_rate_changes"):
                        if expected_dates[0] == expected_dates[1]:
                            self.assertEqual(result[key], [])
                        else:
                            self.assertEqual(len(result[key]), 1)
                            self.assertEqual(result[key][0]["start"], expected_dates[0])
                            self.assertEqual(result[key][0]["end"], expected_dates[1])

    def test_cli_validates_rows_outside_selected_period(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "data.csv"
            path.write_text(",".join(report.COLUMNS) +
                            "\n2026-08-01,Dam,100,-1,25\n2026-08-02,Dam,100,50,50\n")
            output, errors = io.StringIO(), io.StringIO()
            with contextlib.redirect_stdout(output), contextlib.redirect_stderr(errors):
                self.assertEqual(report.main([str(path), "--start", "2026-08-02"]), 1)
            self.assertEqual(output.getvalue(), "")
            self.assertIn("reserve_mm3", errors.getvalue())

    def test_distribution_statistics_cover_empty_singleton_and_skew(self):
        for values, expected_median, expected_stddev in [
            ([], None, None),
            ([""], None, None),
            (["7"], 7, 0),
            (["7", "7"], 7, 0),
            (["", "0", "0", "90"], 0, (1800 ** 0.5)),
        ]:
            with self.subTest(values=values):
                stats = report.measurement_stats(
                    [observation(reserve=value) for value in values])["reserve_mm3"]
                self.assertEqual(stats["median"], expected_median)
                if expected_stddev is None:
                    self.assertIsNone(stats["population_stddev"])
                else:
                    self.assertAlmostEqual(stats["population_stddev"], expected_stddev)

    def test_cli_distribution_statistics_respect_selection_and_grouping(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "data.csv"
            path.write_text(",".join(report.COLUMNS) +
                            "\n2026-07-31,Dam,100,99,99\n2026-08-01,Dam,100,0,0\n"
                            "2026-08-02,Dam,100,10,10\n2026-09-01,Dam,100,50,50\n"
                            "2026-08-01,Other,100,90,90\n")
            output = io.StringIO()
            with contextlib.redirect_stdout(output):
                self.assertEqual(report.main(
                    [str(path), "--dam", "Dam", "--start", "2026-08-01"]), 0)
            result = json.loads(output.getvalue())
            for stats in (result["annual_stats"][0]["measurements"],
                          result["measurements_by_dam"]["Dam"]):
                self.assertEqual(stats["reserve_mm3"]["median"], 10)
                self.assertAlmostEqual(stats["reserve_mm3"]["population_stddev"],
                                       (1400 / 3) ** 0.5)
            august = result["monthly"][0]["measurements"]["reserve_mm3"]
            self.assertEqual(august["median"], 5)
            self.assertEqual(august["population_stddev"], 5)
            september = result["monthly"][1]["measurements"]["reserve_mm3"]
            self.assertEqual(september["median"], 50)
            self.assertEqual(september["population_stddev"], 0)


class CalendarCoverageTests(unittest.TestCase):
    def test_unsorted_dates_leap_day_and_separate_dams(self):
        rows = [observation("2024-03-03"), observation("2024-02-28"),
                observation("2024-03-01"), observation(dam="Other", reserve="")]
        result = report.calendar_coverage_by_dam(rows)
        self.assertEqual(result["Dam"], {
            "expected_days": 5, "observed_days": 3, "missing_days": 2,
            "percent_observed": 60, "longest_gap_days": 1})
        self.assertEqual(result["Other"], {
            "expected_days": 1, "observed_days": 1, "missing_days": 0,
            "percent_observed": 100, "longest_gap_days": 0})
        self.assertEqual(report.calendar_coverage_by_dam([]), {})

    def test_longest_gap_is_not_total_missing_days(self):
        rows = [observation("2026-08-01"), observation("2026-08-05"),
                observation("2026-08-07")]
        result = report.calendar_coverage_by_dam(rows)["Dam"]
        self.assertEqual(result["missing_days"], 4)
        self.assertEqual(result["longest_gap_days"], 3)
        self.assertAlmostEqual(result["percent_observed"], 300 / 7)

    def test_report_coverage_agrees_with_gap_sections(self):
        result = report.build_report([
            observation("2026-08-01"), observation("2026-08-05"),
            observation("2026-08-07"), observation(dam="Other")])
        for dam, coverage in result["calendar_coverage_by_dam"].items():
            self.assertEqual(coverage["missing_days"], result["missing_days_by_dam"][dam])
            intervals = [gap["days"] for gap in result["gap_intervals"] if gap["dam"] == dam]
            self.assertEqual(coverage["missing_days"], sum(intervals))
            self.assertEqual(coverage["longest_gap_days"], max(intervals, default=0))

    def test_cli_calendar_coverage_uses_selected_observed_bounds(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "data.csv"
            path.write_text(",".join(report.COLUMNS) +
                            "\n2026-07-01,Dam,100,25,25\n2026-08-02,Dam,100,,\n"
                            "2026-08-04,Dam,100,0,0\n2026-09-01,Dam,100,25,25\n"
                            "2026-08-01,Other,100,50,50\n")
            output = io.StringIO()
            with contextlib.redirect_stdout(output):
                status = report.main([str(path), "--dam", "Dam",
                                      "--start", "2026-08-01", "--end", "2026-08-31"])
            self.assertEqual(status, 0)
            result = json.loads(output.getvalue())
            coverage = result["calendar_coverage_by_dam"]
            self.assertEqual(list(coverage), ["Dam"])
            self.assertEqual(coverage["Dam"]["expected_days"], 3)
            self.assertEqual(coverage["Dam"]["observed_days"], 2)
            self.assertEqual(coverage["Dam"]["missing_days"], 1)
            self.assertEqual(coverage["Dam"]["longest_gap_days"], 1)
            self.assertAlmostEqual(coverage["Dam"]["percent_observed"], 200 / 3)
            self.assertEqual(result["completeness_by_dam"]["Dam"]["reserve_mm3"]["percent_present"], 50)
