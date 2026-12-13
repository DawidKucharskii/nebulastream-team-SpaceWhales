"""
VBB Mobility Twin - Dataset Replay with NebulaStream (NES)

AI-assisted addition: this replay can select a mockup dataset with --dataset.

How to run:
--------------------------------------------------------------------------------------
1. Terminal 1 (Start the web server for the visualization frontend):
   python3 -m http.server 8000 --directory Queries/VBB

2. Browser:
   Open: http://127.0.0.1:8000/map.html

3. Terminal 2 (Start this simulation and query pipeline):
   python3 Queries/VBB/fullscan.py
   Optional: pass --dataset PATH to replay another dataset folder.
--------------------------------------------------------------------------------------
"""

import argparse
import json
import csv
import tempfile
import time
from pathlib import Path

import yaml

# ---AI--- Imported NebulaStream pipeline and worker modules from codebase
from continuous import NativePipeline, STATES
from serve import ROOT, HERE, command, worker


def get_vehicle_batches(path):
    """
    AI-assisted wording update: read any selected snapshot dataset, yielding each batch at its ID=0 boundary row.
    Yields dict: {"batch": int, "ts": int, "rows": list_of_records}
    """
    batch_rows = []
    active_batch = None
    active_batch_ts = None
    previous_batch = 0
    previous_ts = None

    with open(path) as stream:
        for line_number, line in enumerate(stream):
            if not line.strip():  # Skip blank lines
                continue

            record = json.loads(line)
            batch = int(record["BATCH"])
            ts = int(record["TS"])

            if active_batch is None:
                # Ensure sequential, gapless batch numbers
                if batch != previous_batch + 1:
                    raise ValueError(f"Unexpected batch {batch}, line {line_number}")

                # Ensure timestamps do not decrease across batches
                if previous_ts is not None and ts < previous_ts:
                    raise ValueError(f"Timestamp decreased at line {line_number}")

                active_batch = batch
                active_batch_ts = ts
            elif batch != active_batch:
                raise ValueError(
                    f"Batch {active_batch} has no ID=0 closing row before line {line_number}"
                )

            # All records within a single batch must share the exact same snapshot timestamp
            if ts != active_batch_ts:
                raise ValueError(
                    f"Different TS values in batch {batch}, line {line_number}"
                )

            if int(record["ID"]) == 0:
                if not batch_rows:
                    raise ValueError(f"Empty batch {batch}, line {line_number}")

                # Boundary row reached: yield completed snapshot
                yield {
                    "batch": batch,
                    "ts": active_batch_ts,
                    "rows": batch_rows,
                }

                previous_batch = batch
                previous_ts = active_batch_ts
                batch_rows = []
                active_batch = None
                active_batch_ts = None
            else:
                batch_rows.append(record)

    if active_batch is not None:
        raise ValueError(
            f"File ended inside batch {active_batch} without closing boundary row (ID=0)"
        )


# ---AI--- Run a one-shot NES query over every latest active vehicle after each batch.
def fullscan_query(container, vehicles, stage):
    stage.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(
        prefix=f"{stage.name}-", dir=stage.parent
    ) as temporary_stage:
        stage = Path(temporary_stage)
        snapshot = stage / "snapshot.jsonl"
        results_file = stage / "results.csv"

        snapshot.write_text(
            "".join(json.dumps(vehicle) + "\n" for vehicle in vehicles),
            encoding="utf-8",
        )

        config = yaml.safe_load((HERE / "QFullscan.yaml").read_text(encoding="utf-8"))
        container_stage = Path("/workspace") / stage.relative_to(ROOT)
        config["physical"][0]["source_config"]["file_path"] = str(
            container_stage / snapshot.name
        )
        config["sinks"][0]["config"]["file_path"] = str(
            container_stage / results_file.name
        )
        query_file = stage / "QFullscan.yaml"
        query_file.write_text(yaml.safe_dump(config, sort_keys=False), encoding="utf-8")

        cli = [
            "docker", "exec", container,
            "/workspace/build-main-meos/nes-frontend/apps/nes-cli",
            "-t", str(container_stage / query_file.name),
        ]
        query_id = command(cli + ["start"])
        deadline = time.monotonic() + 45
        while time.monotonic() < deadline:
            statuses = json.loads(command(cli + ["status", query_id]))
            states = [status["query_status"] for status in statuses]
            if states and all(state == "Stopped" for state in states):
                break
            if any(state in ("Failed", "Unreachable", "Error") for state in states):
                raise RuntimeError(f"NES full-scan query failed: {statuses}")
            time.sleep(0.1)
        else:
            raise TimeoutError("NES full-scan query did not finish")

        with results_file.open(newline="", encoding="utf-8") as stream:
            reader = csv.reader(stream)
            try:
                next(reader)
            except StopIteration:
                rows = []
            else:
                rows = [row for row in reader if row]
    return query_id, rows


# ---AI--- Publish only the full-scan hits; the map replaces the previous snapshot.
def export_to_map(pipeline, fullscan_rows, output_dir, query_id):
    """
    Export current snapshot to latest.geojson so map.html updates in real time.
    Coordinates and classifications come from the NES full-scan query.
    """
    features = []
    bbox = json.loads((HERE / "map-region.json").read_text())["bbox"]

    for row in fullscan_rows:
        vehicle_id, ts, update_ts, lon, lat, delay_s, late = row
        late = late.lower() == "true"
        features.append({
            "type": "Feature",
            "geometry": {
                "type": "Point",
                "coordinates": [float(lon), float(lat)]
            },
            "properties": {
                "id": int(vehicle_id),
                "delay_s": int(delay_s) if delay_s not in ("", "NULL", "null") else None,
                "update_age_s": int(pipeline.last_feed) - int(update_ts),
                "nes_late": late,
                "nes_in_region": True,
                "nes_late_in_region": late
            }
        })

    counts = {
        "nes_in_region": sum(1 for f in features if f["properties"]["nes_in_region"]),
        "nes_late": sum(1 for f in features if f["properties"]["nes_late"]),
        "nes_late_in_region": sum(1 for f in features if f["properties"]["nes_late_in_region"])
    }

    geojson_data = {
        "type": "FeatureCollection",
        "metadata": {
            # Use current wall-clock time so serve.py HTTP handler does not flag the replay as stale (503)
            "feed_timestamp": int(time.time()),
            "replay_snapshot_ts": pipeline.last_feed,
            "query_id": pipeline.query_id,
            "fullscan_query_id": query_id,
            "bbox": bbox,
            "query_result_counts": counts
        },
        "features": features
    }

    # Atomic write to latest.geojson to prevent map.html from reading partially written files
    latest_file = output_dir / "latest.geojson"
    temp_file = output_dir / "latest.geojson.tmp"
    temp_file.write_text(json.dumps(geojson_data, ensure_ascii=False))
    temp_file.replace(latest_file)


if __name__ == "__main__":
    # ---AI--- Added dataset selection so this replay can use mockup folders; L remains the default.
    parser = argparse.ArgumentParser(description="Replay a VBB dataset and scan the active vehicle snapshot.")
    parser.add_argument(
        "--dataset",
        type=Path,
        default=HERE / "data/TestDatasets-BerlinMobility/L",
        help="Dataset folder containing vbb_updates.jsonl (default: Dataset L)",
    )
    parser.add_argument("--speed", type=float, default=1.0,
                        help="Replay speed multiplier; 0 processes batches immediately")
    args = parser.parse_args()
    if args.speed < 0:
        parser.error("--speed must be non-negative")

    # ---AI--- Resolve and validate the selected folder before starting NES.
    dataset_dir = args.dataset.expanduser().resolve()
    dataset_path = dataset_dir / "vbb_updates.jsonl"
    if not dataset_path.is_file():
        parser.error(f"Dataset JSONL not found: {dataset_path}")
    output_dir = ROOT / "Output/vbb/live"
    output_dir.mkdir(parents=True, exist_ok=True)

    # ---AI--- Ensure symlink Queries/VBB/latest.geojson -> ../../Output/vbb/live/latest.geojson exists
    # so that "python3 -m http.server 8000 --directory Queries/VBB" can serve the GeoJSON to map.html.
    # The symlink is created relative to its own location (not the working directory).
    symlink_path = ROOT / "Queries/VBB/latest.geojson"
    symlink_target = Path("../../Output/vbb/live/latest.geojson")  # relative path from symlink location
    if not symlink_path.exists() and not symlink_path.is_symlink():
        symlink_path.symlink_to(symlink_target)
        print(f"[setup] Symlink created: {symlink_path} -> {symlink_target}")
    else:
        print(f"[setup] Symlink OK: {symlink_path}")

    last_snapshot_ts = None

    print("--- Starting NebulaStream Worker and Connecting Continuous Pipeline ---")
    # ---AI--- Show which source dataset is being replayed.
    print(f"Dataset: {dataset_dir}")

    # ---AI--- Lifecycle management for NES Docker container and NativePipeline (QLatest.yaml)
    with worker(single_thread=True) as container, NativePipeline(container, output_dir) as pipeline:
        print(f"NebulaStream worker ready (Query ID: {pipeline.query_id})\n")

        for batch in get_vehicle_batches(dataset_path):
            current_ts = batch["ts"]

            # Calculate real-time delay (Delta TS) between consecutive snapshots
            if last_snapshot_ts is not None:
                delta_seconds = current_ts - last_snapshot_ts
            else:
                delta_seconds = 0

            # Simulate real-world arrival delay before sending the next snapshot
            if delta_seconds > 0 and args.speed > 0:
                delay = delta_seconds / args.speed
                print(f"Waiting {delay:g}s (simulating real-world arrival delay)...")
                time.sleep(delay)

            # ---AI--- Forward batch records via TCP socket to NebulaStream
            # NES internally executes LATEST BY (in-memory state) and tgeo_at_stbox (spatial filter)
            pipeline.send(batch["rows"], batch["ts"])

            # ---AI--- Send all latest active positions, including vehicles without a new update.
            latest_vehicles = [
                row for row in pipeline.results.values()
                if row["STATE"] == STATES["active"]
                and row["LON"] != 0.0 and row["LAT"] != 0.0
            ]
            query_id, fullscan_rows = fullscan_query(
                container, latest_vehicles, output_dir / "fullscan"
            )
            # ---AI--- Export the current full-scan hits to the map snapshot.
            export_to_map(pipeline, fullscan_rows, output_dir, query_id)

            # ---AI--- Extract query results evaluated natively by NebulaStream
            all_vehicles = pipeline.results
            print(
                f"Batch {batch['batch']:02d} | "
                f"TS: {current_ts} | "
                f"Delta: +{delta_seconds:2d}s | "
                f"Sent to NES: {len(batch['rows']):4d} | "
                f"In-Memory Total: {len(all_vehicles):4d} | "
                f"Latest active: {len(latest_vehicles):2d} | "
                f"In R1_center: {len(fullscan_rows):2d}"
            )

            last_snapshot_ts = current_ts
