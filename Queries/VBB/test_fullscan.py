import csv
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import yaml

import fullscan
from serve import HERE, ROOT


class FullscanTest(unittest.TestCase):
    def test_get_vehicle_batches_yields_complete_sequential_batches(self):
        records = [
            {"BATCH": 1, "TS": 100, "ID": 11},
            {"BATCH": 1, "TS": 100, "ID": 0},
            {"BATCH": 2, "TS": 100, "ID": 12},
            {"BATCH": 2, "TS": 100, "ID": 0},
        ]
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "updates.jsonl"
            path.write_text("\n".join(json.dumps(row) for row in records) + "\n")

            batches = list(fullscan.get_vehicle_batches(path))

        self.assertEqual(
            batches,
            [
                {"batch": 1, "ts": 100, "rows": [records[0]]},
                {"batch": 2, "ts": 100, "rows": [records[2]]},
            ],
        )

    def test_get_vehicle_batches_rejects_malformed_batch_sequences(self):
        cases = {
            "gap": [
                {"BATCH": 2, "TS": 100, "ID": 1},
                {"BATCH": 2, "TS": 100, "ID": 0},
            ],
            "mixed timestamps": [
                {"BATCH": 1, "TS": 100, "ID": 1},
                {"BATCH": 1, "TS": 101, "ID": 0},
            ],
            "missing boundary": [{"BATCH": 1, "TS": 100, "ID": 1}],
            "empty batch": [{"BATCH": 1, "TS": 100, "ID": 0}],
            "timestamp decreases": [
                {"BATCH": 1, "TS": 101, "ID": 1},
                {"BATCH": 1, "TS": 101, "ID": 0},
                {"BATCH": 2, "TS": 100, "ID": 2},
                {"BATCH": 2, "TS": 100, "ID": 0},
            ],
            "missing previous boundary": [
                {"BATCH": 1, "TS": 100, "ID": 1},
                {"BATCH": 2, "TS": 100, "ID": 2},
            ],
        }

        for name, records in cases.items():
            with self.subTest(name=name), tempfile.TemporaryDirectory() as directory:
                path = Path(directory) / "updates.jsonl"
                path.write_text("".join(json.dumps(row) + "\n" for row in records))
                with self.assertRaises(ValueError):
                    list(fullscan.get_vehicle_batches(path))

    def test_fullscan_query_writes_snapshot_and_reads_nes_csv(self):
        vehicle = {
            "ID": 7,
            "TS": 100,
            "UPDATE_TS": 90,
            "BATCH": 1,
            "STATE": 1,
            "LON": 13.4,
            "LAT": 52.51,
            "DELAY_S": 200,
        }
        returned = [
            ["ID:UINT64", "TS:UINT64", "UPDATE_TS:UINT64", "LON:FLOAT64",
             "LAT:FLOAT64", "DELAY_S:INT64", "NES_LATE:BOOLEAN"],
            ["7", "100", "90", "13.4", "52.51", "200", "true"],
        ]
        observed = {}

        def fake_command(args):
            if args[-1] == "start":
                query_config_path = ROOT / args[args.index("-t") + 1].removeprefix(
                    "/workspace/"
                )
                query_config = yaml.safe_load(query_config_path.read_text())
                observed["config"] = query_config
                observed["snapshot"] = [
                    json.loads(line)
                    for line in (ROOT / query_config["physical"][0]["source_config"]["file_path"]
                                 .removeprefix("/workspace/")).read_text().splitlines()
                ]
                results_path = ROOT / query_config["sinks"][0]["config"]["file_path"].removeprefix(
                    "/workspace/"
                )
                with results_path.open("w", newline="") as stream:
                    csv.writer(stream).writerows(returned)
                return "query-123"
            return json.dumps([{"query_status": "Stopped"}])

        with tempfile.TemporaryDirectory(dir=ROOT) as directory:
            stage = Path(directory) / "fullscan"
            with patch.object(fullscan, "command", side_effect=fake_command):
                query_id, rows = fullscan.fullscan_query("container-1", [vehicle], stage)

        self.assertEqual(query_id, "query-123")
        self.assertEqual(rows, [returned[1]])
        self.assertEqual(observed["snapshot"], [vehicle])
        self.assertIn("tgeo_at_stbox", observed["config"]["query"])
        self.assertEqual(
            observed["config"]["sinks"][0]["config"]["output_format"], "CSV"
        )

    def test_fullscan_query_reports_nes_failure(self):
        def fake_command(args):
            return "query-456" if args[-1] == "start" else json.dumps(
                [{"query_status": "Failed"}]
            )

        with tempfile.TemporaryDirectory(dir=ROOT) as directory:
            with patch.object(fullscan, "command", side_effect=fake_command):
                with self.assertRaisesRegex(RuntimeError, "NES full-scan query failed"):
                    fullscan.fullscan_query("container-1", [], Path(directory) / "scan")

    def test_export_to_map_publishes_geojson_and_counts(self):
        pipeline = type("Pipeline", (), {"last_feed": 100, "query_id": "continuous-1"})()
        rows = [
            ["7", "100", "90", "13.4", "52.51", "200", "true"],
            ["8", "100", "95", "13.41", "52.52", "NULL", "false"],
        ]
        with tempfile.TemporaryDirectory() as directory, patch.object(
            fullscan.time, "time", return_value=200
        ):
            output = Path(directory)
            fullscan.export_to_map(pipeline, rows, output, "fullscan-1")

            published = json.loads((output / "latest.geojson").read_text())

        self.assertEqual(published["type"], "FeatureCollection")
        self.assertEqual(published["metadata"]["feed_timestamp"], 200)
        self.assertEqual(published["metadata"]["replay_snapshot_ts"], 100)
        self.assertEqual(published["metadata"]["query_id"], "continuous-1")
        self.assertEqual(published["metadata"]["fullscan_query_id"], "fullscan-1")
        self.assertEqual(
            published["metadata"]["query_result_counts"],
            {"nes_in_region": 2, "nes_late": 1, "nes_late_in_region": 1},
        )
        self.assertEqual(published["features"][0]["properties"]["update_age_s"], 10)
        self.assertIsNone(published["features"][1]["properties"]["delay_s"])
        self.assertFalse(published["features"][1]["properties"]["nes_late"])
        self.assertFalse((output / "latest.geojson.tmp").exists())

    def test_fullscan_query_region_matches_map(self):
        bounds = json.loads((HERE / "map-region.json").read_text())["bbox"]
        query = yaml.safe_load((HERE / "QFullscan.yaml").read_text())["query"]
        expression = ", ".join(f"FLOAT64({value})" for value in bounds)
        self.assertIn(expression, query.replace("\n", " "))


if __name__ == "__main__":
    unittest.main()
