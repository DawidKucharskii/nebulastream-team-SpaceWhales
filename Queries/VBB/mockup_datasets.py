"""Create deterministic, synthetic variants of the recorded VBB Dataset L.
AI-generated implementation; the requirements are summarized below.
"""

# USER-PROVIDED REQUIREMENTS (decisions, not Python implementation):
# - Use Dataset L as the source and leave it unchanged.
# - Create a dataset with only U-Bahn lines U1-U9.
# - Create a five-copy load dataset and a dataset with a 2x-compressed timeline.
# - Keep vehicle IDs at least 8 digits long; reserve ID=0 for batch boundaries.
#
# ---AI--- Everything from this point through the end of this file is the
# Python implementation generated from those requirements.

import argparse
import csv
import json
import math
import tempfile
from pathlib import Path


HERE = Path(__file__).resolve().parent
DATASETS = HERE / "data/TestDatasets-BerlinMobility"
DEFAULT_SOURCE = DATASETS / "L"
DEFAULT_OUTPUT = DATASETS / "mockups"
MOCK_ID_BASE = 100_000_000

UPDATE_FIELDS = ("ID", "TS", "UPDATE_TS", "BATCH", "STATE", "LON", "LAT", "DELAY_S")
UPDATE_CSV_HEADER = (
    "id:UINT64:NOT_NULLABLE,ts:UINT64:NOT_NULLABLE,"
    "update_ts:UINT64:NOT_NULLABLE,batch:UINT64:NOT_NULLABLE,"
    "state:UINT64:NOT_NULLABLE,lon:FLOAT64:NOT_NULLABLE,"
    "lat:FLOAT64:NOT_NULLABLE,delay_s:INT64:IS_NULLABLE"
).split(",")
COUNTS_HEADER = (
    "batch:UINT64:NOT_NULLABLE,ts:UINT64:NOT_NULLABLE,"
    "rect:VARSIZED:NOT_NULLABLE,vehicles:UINT64:NOT_NULLABLE,"
    "late:UINT64:NOT_NULLABLE"
).split(",")
MATCHES_HEADER = (
    "batch:UINT64:NOT_NULLABLE,ts:UINT64:NOT_NULLABLE,"
    "rect:VARSIZED:NOT_NULLABLE,id:UINT64:NOT_NULLABLE,"
    "late:BOOLEAN:NOT_NULLABLE"
).split(",")
LATE_THRESHOLD_S = 180
UBAHN_LINES = {f"U{number}" for number in range(1, 10)}


def read_typed_csv(path):
    """Read the repository's name:TYPE:NULLABILITY CSV header format."""
    with path.open(newline="", encoding="utf-8") as stream:
        reader = csv.reader(stream)
        try:
            typed_header = next(reader)
        except StopIteration as error:
            raise ValueError(f"CSV has no header: {path}") from error

        field_names = [field.split(":", 1)[0] for field in typed_header]
        rows = []
        for line_number, values in enumerate(reader, start=2):
            if not values:
                continue
            if len(values) != len(field_names):
                raise ValueError(f"Wrong number of CSV values at {path}:{line_number}")
            rows.append(dict(zip(field_names, values)))
    return typed_header, rows


def write_typed_csv(path, typed_header, rows, field_names=None):
    if field_names is None:
        field_names = [field.split(":", 1)[0] for field in typed_header]
    with path.open("w", newline="", encoding="utf-8") as stream:
        writer = csv.writer(stream, lineterminator="\n")
        writer.writerow(typed_header)
        for row in rows:
            writer.writerow([row.get(name, "") for name in field_names])


def read_batches(path):
    """Yield complete batches, retaining their ID=0 closing records."""
    batch_rows = []
    active_batch = None
    active_ts = None
    previous_batch = 0
    previous_ts = None

    with path.open(encoding="utf-8") as stream:
        for line_number, line in enumerate(stream, start=1):
            if not line.strip():
                continue
            record = json.loads(line)
            batch = int(record["BATCH"])
            timestamp = int(record["TS"])

            if active_batch is None:
                if batch != previous_batch + 1:
                    raise ValueError(f"Unexpected batch {batch} at line {line_number}")
                if previous_ts is not None and timestamp < previous_ts:
                    raise ValueError(f"Timestamp decreases at line {line_number}")
                active_batch, active_ts = batch, timestamp
            elif batch != active_batch:
                raise ValueError(
                    f"Batch {active_batch} has no ID=0 closing row before line {line_number}"
                )

            if timestamp != active_ts:
                raise ValueError(f"Different timestamps in batch {batch} at line {line_number}")

            if int(record["ID"]) == 0:
                if not batch_rows:
                    raise ValueError(f"Empty batch {batch} at line {line_number}")
                yield {
                    "batch": batch,
                    "ts": active_ts,
                    "rows": batch_rows,
                    "boundary": record,
                }
                previous_batch, previous_ts = batch, active_ts
                batch_rows = []
                active_batch = active_ts = None
            else:
                batch_rows.append(record)

    if active_batch is not None:
        raise ValueError(f"File ends before batch {active_batch} has its ID=0 closing row")


def load_source(source_dir):
    if not source_dir.is_dir():
        raise FileNotFoundError(f"Dataset folder does not exist: {source_dir}")
    for filename in ("vbb_updates.jsonl", "trips.csv", "metadata.json"):
        if not (source_dir / filename).is_file():
            raise FileNotFoundError(f"Required source file is missing: {source_dir / filename}")

    trips_header, trips = read_typed_csv(source_dir / "trips.csv")
    trip_by_id = {}
    for trip in trips:
        vehicle_id = int(trip["id"])
        if vehicle_id in trip_by_id:
            raise ValueError(f"Duplicate ID in trips.csv: {vehicle_id}")
        trip_by_id[vehicle_id] = trip

    source_metadata = json.loads((source_dir / "metadata.json").read_text(encoding="utf-8"))
    rectangles_header, rectangles = read_typed_csv(DATASETS / "rectangles.csv")
    normalized_rectangles = [
        {
            "rect": row["rect"],
            "west": float(row["west"]),
            "east": float(row["east"]),
            "south": float(row["south"]),
            "north": float(row["north"]),
        }
        for row in rectangles
    ]
    return trips_header, trips, trip_by_id, source_metadata, rectangles_header, normalized_rectangles


def write_update_record(json_stream, csv_writer, record):
    json_stream.write(json.dumps(record, ensure_ascii=False) + "\n")
    csv_writer.writerow([record.get(field) for field in UPDATE_FIELDS])


def compress_timestamp(value, origin, factor):
    """Compress elapsed event time while keeping integer, nondecreasing seconds."""
    # Keep the first batch time fixed and scale only the elapsed time after it.
    return origin + math.floor((int(value) - origin) / factor)


def make_dataset(
    *,
    name,
    output_dir,
    source_dir,
    trips_header,
    output_trips,
    source_metadata,
    rectangles,
    transform,
    transformation,
    lines_description,
    transform_boundary=None,
):
    output_dir.mkdir(parents=True)
    rows_written = 0
    batch_count = 0
    first_ts = None
    last_ts = None

    with (output_dir / "vbb_updates.jsonl").open("w", encoding="utf-8") as json_stream, (
        output_dir / "vbb_updates.csv"
    ).open("w", newline="", encoding="utf-8") as csv_stream:
        csv_writer = csv.writer(csv_stream, lineterminator="\n")
        csv_writer.writerow(UPDATE_CSV_HEADER)

        for batch in read_batches(source_dir / "vbb_updates.jsonl"):
            output_rows = transform(batch["rows"])
            if not output_rows:
                raise ValueError(
                    f"Transformation produced an empty batch {batch['batch']}; "
                    "the current replay parser requires non-empty batches"
                )
            if transform_boundary is None:
                output_boundary = dict(batch["boundary"])
            else:
                output_boundary = transform_boundary(dict(batch["boundary"]))
            output_ts = int(output_boundary["TS"])
            if any(int(row["TS"]) != output_ts for row in output_rows):
                raise ValueError(f"Transformation created mixed timestamps in batch {batch['batch']}")
            if int(output_boundary["ID"]) != 0:
                raise ValueError("Transformation changed the ID=0 batch boundary")

            if first_ts is None:
                first_ts = output_ts
            last_ts = output_ts
            batch_count += 1
            for record in output_rows:
                write_update_record(json_stream, csv_writer, record)
            write_update_record(json_stream, csv_writer, output_boundary)
            rows_written += len(output_rows)

    write_typed_csv(output_dir / "trips.csv", trips_header, output_trips)
    matches_count, reference_batches = write_references(output_dir, rectangles)

    metadata = {
        "dataset": name,
        "synthetic": True,
        "derived_from": source_metadata.get("dataset", source_dir.name),
        "source": source_metadata.get("source", "VBB GTFS-Realtime; see Dataset L attribution"),
        "static_gtfs_sha256": source_metadata.get("static_gtfs_sha256"),
        "lines": lines_description,
        "snapshots_recorded": source_metadata.get("snapshots_recorded"),
        "batches": batch_count,
        "first_ts": first_ts,
        "last_ts": last_ts,
        "rows_excluding_boundaries": rows_written,
        "trip_instances": len(output_trips),
        "reference_rows": matches_count,
        "reference_count_rows": reference_batches * len(rectangles),
        "late_threshold_s": LATE_THRESHOLD_S,
        "transformation": transformation,
        "license": "Derived from VBB data licensed under CC BY 4.0; attribution retained from Dataset L.",
    }
    (output_dir / "metadata.json").write_text(
        json.dumps(metadata, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )

    return metadata


def write_references(output_dir, rectangles):
    """Recompute the documented latest-version, active-state rectangle oracle."""
    latest_by_id = {}
    count_rows = []
    match_rows = []

    for batch in read_batches(output_dir / "vbb_updates.jsonl"):
        for record in batch["rows"]:
            vehicle_id = int(record["ID"])
            # UPDATE_TS is the primary version; BATCH breaks ties consistently.
            version = (int(record["UPDATE_TS"]), int(record["BATCH"]))
            previous = latest_by_id.get(vehicle_id)
            if previous is None or version > (
                int(previous["UPDATE_TS"]), int(previous["BATCH"])
            ):
                latest_by_id[vehicle_id] = record

        # A vehicle is in this snapshot only if its latest update is from this
        # batch and it is active; older stored versions are not current hits.
        current = [
            record
            for record in latest_by_id.values()
            if int(record["BATCH"]) == batch["batch"] and int(record["STATE"]) == 1
        ]
        for rectangle in rectangles:
            hits = []
            for record in current:
                longitude = float(record["LON"])
                latitude = float(record["LAT"])
                if (
                    rectangle["west"] <= longitude <= rectangle["east"]
                    and rectangle["south"] <= latitude <= rectangle["north"]
                ):
                    delay = record.get("DELAY_S")
                    late = delay is not None and int(delay) > LATE_THRESHOLD_S
                    hits.append((int(record["ID"]), late))
            hits.sort(key=lambda hit: hit[0])
            count_rows.append(
                {
                    "batch": batch["batch"],
                    "ts": batch["ts"],
                    "rect": rectangle["rect"],
                    "vehicles": len(hits),
                    "late": sum(late for _, late in hits),
                }
            )
            for vehicle_id, late in hits:
                match_rows.append(
                    {
                        "batch": batch["batch"],
                        "ts": batch["ts"],
                        "rect": rectangle["rect"],
                        "id": vehicle_id,
                        "late": str(late).lower(),
                    }
                )

    write_typed_csv(output_dir / "reference_counts.csv", COUNTS_HEADER, count_rows)
    write_typed_csv(output_dir / "reference_matches.csv", MATCHES_HEADER, match_rows)
    return len(match_rows), len(count_rows) // len(rectangles)


def verify_batches(path, expected_batches=None):
    batches = list(read_batches(path))
    if expected_batches is not None and len(batches) != expected_batches:
        raise ValueError(f"Expected {expected_batches} batches, found {len(batches)}")
    for batch in batches:
        if not batch["rows"]:
            raise ValueError(f"Batch {batch['batch']} has no vehicle rows")
        if any(int(row["BATCH"]) != batch["batch"] for row in batch["rows"]):
            raise ValueError(f"Wrong batch number in batch {batch['batch']}")
    return batches


def generate(
    source_dir=DEFAULT_SOURCE,
    output_root=DEFAULT_OUTPUT,
    copies=5,
    speed_factor=2.0,
    only_load=False,
    replace_load=False,
):
    source_dir = source_dir.expanduser().resolve()
    output_root = output_root.expanduser().resolve()
    if copies < 2:
        raise ValueError("copies must be at least 2")
    if not math.isfinite(speed_factor) or speed_factor <= 1:
        raise ValueError("speed_factor must be greater than 1")
    if replace_load and not only_load:
        raise ValueError("--replace-load requires --only-load")

    (
        trips_header,
        source_trips,
        trip_by_id,
        source_metadata,
        _rectangles_header,
        rectangles,
    ) = load_source(source_dir)
    output_root.mkdir(parents=True, exist_ok=True)
    names = ("L_ubahn_only", f"L_load_x{copies}", f"L_speed_x{speed_factor:g}".replace(".", "_"))
    requested_names = (names[1],) if only_load else names
    existing = [output_root / name for name in requested_names if (output_root / name).exists()]
    if replace_load:
        target = output_root / names[1]
        metadata_path = target / "metadata.json"
        if not metadata_path.is_file():
            raise ValueError(f"Refusing to replace unrecognized dataset folder: {target}")
        old_metadata = json.loads(metadata_path.read_text(encoding="utf-8"))
        if not (
            old_metadata.get("synthetic") is True
            and old_metadata.get("derived_from") == source_metadata.get("dataset", source_dir.name)
            and old_metadata.get("dataset") == names[1]
        ):
            raise ValueError(f"Refusing to replace dataset without matching generated metadata: {target}")
        existing = [path for path in existing if path != target]
    if existing:
        raise FileExistsError(
            "Refusing to overwrite existing mockup dataset(s): "
            + ", ".join(str(path) for path in existing)
        )

    source_batch_count = len(verify_batches(source_dir / "vbb_updates.jsonl"))
    ubahn_ids = {
        int(trip["id"]) for trip in source_trips if trip["line"] in UBAHN_LINES
    }
    if not ubahn_ids:
        raise ValueError("No U-Bahn IDs found in trips.csv (expected lines U1 to U9)")
    ubahn_trips = [trip for trip in source_trips if int(trip["id"]) in ubahn_ids]

    def select_ubahn(rows):
        return [dict(row) for row in rows if int(row["ID"]) in ubahn_ids]

    ubahn_metadata = None
    if not only_load:
        ubahn_metadata = make_dataset(
            name="L_ubahn_only",
            output_dir=output_root / names[0],
            source_dir=source_dir,
            trips_header=trips_header,
            output_trips=ubahn_trips,
            source_metadata=source_metadata,
            rectangles=rectangles,
            transform=select_ubahn,
            transformation={"kind": "line_filter", "lines": sorted(UBAHN_LINES)},
            lines_description=sorted(UBAHN_LINES),
        )
        verify_batches(output_root / names[0] / "vbb_updates.jsonl", source_batch_count)

    # Give every (copy, original ID) a stable uint64 ID with at least 9 digits.
    # ID=0 remains reserved for the batch boundary and is never copied.
    source_ids = sorted(trip_by_id)
    id_map = {
        (copy_number, source_id): MOCK_ID_BASE + copy_number * len(source_ids) + position
        for copy_number in range(copies)
        for position, source_id in enumerate(source_ids)
    }
    load_trips = []
    for copy_number in range(copies):
        for trip in source_trips:
            copied_trip = dict(trip)
            copied_trip["id"] = str(id_map[(copy_number, int(trip["id"]))])
            load_trips.append(copied_trip)

    def duplicate_rows(rows):
        output = []
        for copy_number in range(copies):
            for row in rows:
                source_id = int(row["ID"])
                if source_id not in trip_by_id:
                    raise ValueError(f"Update row ID {source_id} has no trips.csv mapping")
                copied = dict(row)
                copied["ID"] = id_map[(copy_number, source_id)]
                output.append(copied)
        return output

    load_target = output_root / names[1]
    staging_context = None
    load_output_dir = load_target
    if replace_load:
        # Build the replacement separately so the existing dataset survives a failed generation.
        staging_context = tempfile.TemporaryDirectory(prefix=f".{names[1]}-", dir=output_root)
        load_output_dir = Path(staging_context.name) / names[1]
    try:
        load_metadata = make_dataset(
            name=f"L_load_x{copies}",
            output_dir=load_output_dir,
            source_dir=source_dir,
            trips_header=trips_header,
            output_trips=load_trips,
            source_metadata=source_metadata,
            rectangles=rectangles,
            transform=duplicate_rows,
            transformation={
                "kind": "vehicle_copy",
                "copies_total": copies,
                "mock_id_base": MOCK_ID_BASE,
                "coordinate_offset": 0,
            },
            lines_description=source_metadata.get("lines", "same lines as source L"),
        )
        verify_batches(load_output_dir / "vbb_updates.jsonl", source_batch_count)
        if replace_load:
            previous_version = Path(staging_context.name) / "previous-generated-version"
            load_target.rename(previous_version)
            try:
                load_output_dir.rename(load_target)
            except Exception:
                previous_version.rename(load_target)
                raise
    finally:
        if staging_context is not None:
            staging_context.cleanup()

    source_first_batch = next(read_batches(source_dir / "vbb_updates.jsonl"))
    time_origin = int(source_first_batch["ts"])

    def compress_rows(rows):
        output = []
        for row in rows:
            transformed = dict(row)
            transformed["TS"] = compress_timestamp(row["TS"], time_origin, speed_factor)
            update_ts = int(row["UPDATE_TS"])
            # UPDATE_TS=0 means “missing” in this dataset, so leave that sentinel untouched.
            transformed["UPDATE_TS"] = (
                0 if update_ts == 0 else compress_timestamp(update_ts, time_origin, speed_factor)
            )
            output.append(transformed)
        return output

    def compress_boundary(boundary):
        return compress_rows([boundary])[0]

    speed_metadata = None
    if not only_load:
        speed_metadata = make_dataset(
            name=names[2],
            output_dir=output_root / names[2],
            source_dir=source_dir,
            trips_header=trips_header,
            output_trips=source_trips,
            source_metadata=source_metadata,
            rectangles=rectangles,
            transform=compress_rows,
            transform_boundary=compress_boundary,
            transformation={
                "kind": "time_compression",
                "factor": speed_factor,
                "formula": "origin + floor((timestamp - origin) / factor)",
                "zero_update_timestamp_preserved": True,
            },
            lines_description=source_metadata.get("lines", "same lines as source L"),
        )
        verify_batches(output_root / names[2] / "vbb_updates.jsonl", source_batch_count)

    if ubahn_metadata is not None:
        print(f"Created {output_root / names[0]}: {ubahn_metadata['rows_excluding_boundaries']} rows, "
              f"{ubahn_metadata['trip_instances']} U-Bahn trip instances, {ubahn_metadata['batches']} batches")
    print(f"Created {output_root / names[1]}: {load_metadata['rows_excluding_boundaries']} rows, "
          f"{load_metadata['trip_instances']} remapped IDs, {load_metadata['batches']} batches")
    if speed_metadata is not None:
        print(f"Created {output_root / names[2]}: {speed_metadata['rows_excluding_boundaries']} rows, "
              f"timestamps compressed by {speed_factor:g}x, {speed_metadata['batches']} batches")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, default=DEFAULT_SOURCE,
                        help="Source dataset folder (default: Dataset L)")
    parser.add_argument("--output-root", type=Path, default=DEFAULT_OUTPUT,
                        help="New folder in which the three variants are created")
    parser.add_argument("--copies", type=int, default=5,
                        help="Total copies in the load variant, including the original (default: 5)")
    parser.add_argument("--speed-factor", type=float, default=2.0,
                        help="Time-axis compression factor for the accelerated variant (default: 2)")
    parser.add_argument("--only-load", action="store_true",
                        help="Generate only the load-test variant")
    parser.add_argument("--replace-load", action="store_true",
                        help="Replace an existing generated load variant; requires --only-load")
    args = parser.parse_args()
    try:
        generate(
            args.source,
            args.output_root,
            args.copies,
            args.speed_factor,
            args.only_load,
            args.replace_load,
        )
    except (FileNotFoundError, FileExistsError, ValueError, json.JSONDecodeError) as error:
        parser.error(str(error))


if __name__ == "__main__":
    main()


# ---AI--- End of AI-generated implementation.
