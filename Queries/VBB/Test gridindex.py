#!/usr/bin/env python3
"""Integration test for the GRIDINDEX operator (query: QGridIndexTest.yaml). No live data is used.

Place next to serve.py (Queries/VBB). Run from that folder:

    python test_gridindex.py --model-only     # check the test's own expectations; needs no NES and no Docker
    python test_gridindex.py --simulate       # run the whole harness against a fake NES built from the model
    python test_gridindex.py                  # real run: starts a worker container, deploys QGridIndexTest.yaml
    python test_gridindex.py --replay vbb_updates.jsonl --stress 50

Wire protocol under test (see GridIndexPhysicalOperator):
  * id == 0   batch boundary / acknowledgement. Always passes; the harness uses it to know a round is complete.
  * id == 1   rectangle query. Sets the active rectangle (MINLON, MAXLON, MINLAT, MAXLAT) and makes the operator emit
              one record for every vehicle currently inside it. The row itself is not forwarded.
  * otherwise vehicle update. Forwarded only if its version (UPDATE_TS << 32 | BATCH) is newer than the stored one
              AND the position lies inside the active rectangle. It is stored either way.

The `Model` class below is a plain-Python statement of that behaviour. Every scenario step also carries a hand-written
expected set of IDs, and `--model-only` checks the model against them, so the model cannot silently drift from the intent.



This test was written by claude AI for the given QGridIndexTest.yaml query and the GridIndexPhysicalOperator.
"""
import argparse
import json
import math
import random
import socket
import sys
import tempfile
import time
from pathlib import Path

# Hard-coded in GridIndexOperatorHandler: grid extent and initial active rectangle (minLon, maxLon, minLat, maxLat).
EXTENT = (13.0, 13.8, 52.3, 52.7)
DEFAULT_RECT = (13.375, 13.43, 52.485, 52.54)
RECT_ID = 1
ACK_ID = 0
ACK_UPDATE_TS = 1_000_000_000
OUTPUT_FIELDS = ('ID', 'TS', 'UPDATE_TS', 'BATCH', 'STATE', 'LON', 'LAT')


# --------------------------------------------------------------------------------------------------------------------
# Rows
# --------------------------------------------------------------------------------------------------------------------
def _row(**fields):
    base = dict(ID=0, TS=0, UPDATE_TS=0, BATCH=0, STATE=0, LON=0.0, LAT=0.0, DELAY_S=None,
                MINLON=None, MAXLON=None, MINLAT=None, MAXLAT=None)
    base.update(fields)
    return base


def vehicle(vid, update_ts, batch, lon, lat, state=1):
    assert vid not in (ACK_ID, RECT_ID), 'ids 0 and 1 are reserved for the boundary and rectangle rows'
    return _row(ID=vid, TS=update_ts, UPDATE_TS=update_ts, BATCH=batch, STATE=state, LON=lon, LAT=lat)


def inactive(vid, update_ts, batch):
    """A vehicle without position, as the VBB adapter sends it: state != active and 0,0 coordinates."""
    return vehicle(vid, update_ts, batch, 0.0, 0.0, state=3)


def rectangle(min_lon, max_lon, min_lat, max_lat):
    return _row(ID=RECT_ID, MINLON=min_lon, MAXLON=max_lon, MINLAT=min_lat, MAXLAT=max_lat)


def ack(batch):
    return _row(ID=ACK_ID, TS=ACK_UPDATE_TS, UPDATE_TS=ACK_UPDATE_TS, BATCH=batch)


def version(row):
    return (row['UPDATE_TS'] << 32) | row['BATCH']


# --------------------------------------------------------------------------------------------------------------------
# Reference model of the operator
# --------------------------------------------------------------------------------------------------------------------
def inside(rect, lon, lat):
    return rect[0] <= lon <= rect[1] and rect[2] <= lat <= rect[3]


class Model:
    def __init__(self):
        self.entries = {}  # id -> latest accepted row (stored whether or not it passed the rectangle)
        self.rect = DEFAULT_RECT

    def step(self, row):
        """Rows the operator emits downstream for this input row."""
        key = row['ID']
        if key == RECT_ID:
            rect = (row['MINLON'], row['MAXLON'], row['MINLAT'], row['MAXLAT'])
            if rect[0] > rect[1] or rect[2] > rect[3]:
                raise ValueError('inverted rectangle: the handler throws std::invalid_argument')
            self.rect = rect
            # Only vehicles that sit in a grid cell (= inside the extent) can be found by the query.
            return [e for e in self.entries.values()
                    if inside(EXTENT, e['LON'], e['LAT']) and inside(self.rect, e['LON'], e['LAT'])]
        old = self.entries.get(key)
        if old is not None and version(row) <= version(old):
            return []
        self.entries[key] = row
        if key == ACK_ID or inside(self.rect, row['LON'], row['LAT']):
            return [row]
        return []

    def run(self, rows):
        return [out for row in rows if row['ID'] != ACK_ID for out in self.step(row)]


# --------------------------------------------------------------------------------------------------------------------
# Comparison
# --------------------------------------------------------------------------------------------------------------------
def _key(row):
    return (row['ID'], row['UPDATE_TS'], row['BATCH'])


def compare(expected, actual, tol=1e-6):
    problems = []
    exp = sorted(expected, key=_key)
    act = sorted(actual, key=_key)
    exp_keys = [_key(r) for r in exp]
    act_keys = [_key(r) for r in act]
    missing = [k for k in exp_keys if exp_keys.count(k) > act_keys.count(k)]
    extra = [k for k in act_keys if act_keys.count(k) > exp_keys.count(k)]
    if missing:
        problems.append(f'missing {len(set(missing))} row(s), e.g. (id, update_ts, batch) = {sorted(set(missing))[:5]}')
    if extra:
        problems.append(f'unexpected {len(set(extra))} row(s), e.g. (id, update_ts, batch) = {sorted(set(extra))[:5]}')
    if not missing and not extra:
        for e, a in zip(exp, act):
            for field in OUTPUT_FIELDS:
                same = math.isclose(e[field], a[field], abs_tol=tol) if field in ('LON', 'LAT') else e[field] == a[field]
                if not same:
                    problems.append(f'id {e["ID"]}: {field} expected {e[field]!r}, got {a[field]!r}')
    return problems


# --------------------------------------------------------------------------------------------------------------------
# Scenarios
# --------------------------------------------------------------------------------------------------------------------
class Step:
    def __init__(self, label, rows, expect=None):
        self.label, self.rows, self.expect = label, rows, (None if expect is None else set(expect))


class Scenario:
    def __init__(self, name, doc, steps, soft=False):
        self.name, self.doc, self.steps, self.soft = name, doc, steps, soft


IN_BOX = (13.40, 52.51)      # inside the default rectangle
IN_EXTENT = (13.60, 52.60)   # inside the grid extent, outside the default rectangle
OUTSIDE = (14.50, 53.00)     # outside the grid extent
WHOLE = EXTENT


def scenarios():
    out = []

    out.append(Scenario('default_rectangle_filters', 'only vehicles inside the initial rectangle pass', [
        Step('three vehicles', [vehicle(10, 100, 1, *IN_BOX), vehicle(11, 100, 1, *IN_EXTENT), vehicle(12, 100, 1, *OUTSIDE)],
             expect={10}),
    ]))

    out.append(Scenario('default_rectangle_corners', 'points exactly on the default rectangle (precision-sensitive)', [
        Step('both corners', [vehicle(13, 100, 1, 13.375, 52.485), vehicle(14, 100, 1, 13.43, 52.54)], expect={13, 14}),
    ], soft=True))

    out.append(Scenario('version_rules', 'older and equal versions are dropped; batch breaks ties; newer passes', [
        Step('first', [vehicle(20, 100, 1, 13.40, 52.51)], expect={20}),
        Step('older update_ts', [vehicle(20, 99, 5, 13.41, 52.52)], expect=set()),
        Step('equal version', [vehicle(20, 100, 1, 13.41, 52.52)], expect=set()),
        Step('same update_ts, higher batch', [vehicle(20, 100, 2, 13.41, 52.52)], expect={20}),
        Step('newer update_ts', [vehicle(20, 101, 0, 13.42, 52.53)], expect={20}),
        Step('stale again', [vehicle(20, 100, 9, 13.40, 52.51)], expect=set()),
    ]))

    out.append(Scenario('move_out_and_back', 'a vehicle that leaves the rectangle is stored but not forwarded', [
        Step('inside', [vehicle(30, 100, 1, *IN_BOX)], expect={30}),
        Step('moves outside', [vehicle(30, 101, 1, *IN_EXTENT)], expect=set()),
        Step('query whole extent', [rectangle(*WHOLE)], expect={30}),
        Step('moves back inside', [vehicle(30, 102, 1, 13.40, 52.51)], expect={30}),  # active rect is still the whole extent
        Step('query default box', [rectangle(*DEFAULT_RECT)], expect={30}),
    ]))

    out.append(Scenario('rectangle_query', 'a rectangle row returns exactly the vehicles inside it (edges inclusive)', [
        Step('vehicles under the default rectangle (none inside)', [
            vehicle(101, 100, 1, 13.3, 52.55),     # inside R
            vehicle(102, 100, 1, 13.25, 52.5),     # corner of R
            vehicle(103, 100, 1, 13.5, 52.625),    # opposite corner of R
            vehicle(104, 100, 1, 13.5, 52.55),     # east edge of R
            vehicle(105, 100, 1, 13.2, 52.55),     # west of R
            vehicle(106, 100, 1, 13.6, 52.55),     # east of R
            vehicle(107, 100, 1, 13.3, 52.4),      # south of R
            vehicle(108, 100, 1, 13.3, 52.65),     # north of R
            vehicle(109, 100, 1, 13.499, 52.6249),  # just inside, in a partly covered cell
            vehicle(110, 100, 1, 13.5001, 52.55),   # just outside, same cell as 109's column
        ], expect=set()),
        Step('rectangle R', [rectangle(13.25, 13.5, 52.5, 52.625)], expect={101, 102, 103, 104, 109}),
        Step('larger rectangle', [rectangle(13.2, 13.6, 52.4, 52.7)], expect=set(range(101, 111))),
        Step('narrow strip', [rectangle(13.3, 13.3, 52.0, 53.0)], expect={101, 107, 108}),
    ]))

    out.append(Scenario('rectangle_edges_one_ulp_outside', 'points one ulp outside each edge are excluded (precision-sensitive)', [
        Step('points', [
            vehicle(120, 100, 1, 13.5, 52.55),                         # exactly on the east edge: inside
            vehicle(121, 100, 1, math.nextafter(13.5, 99.0), 52.55),   # one ulp east of it
            vehicle(122, 100, 1, math.nextafter(13.25, 0.0), 52.55),   # one ulp west of the west edge
            vehicle(123, 100, 1, 13.3, math.nextafter(52.625, 99.0)),  # one ulp north
            vehicle(124, 100, 1, 13.3, math.nextafter(52.5, 0.0)),     # one ulp south
        ], expect=set()),
        Step('query', [rectangle(13.25, 13.5, 52.5, 52.625)], expect={120}),
    ], soft=True))

    out.append(Scenario('rectangle_partly_outside_extent', 'vehicles outside the grid extent are never returned by a query', [
        Step('vehicles', [vehicle(50, 100, 1, 13.75, 52.65), vehicle(51, 100, 1, 13.9, 52.65), vehicle(52, 100, 1, 13.75, 52.8)],
             expect=set()),
        Step('rectangle crossing the extent edge', [rectangle(13.7, 14.5, 52.6, 53.0)], expect={50}),
        # documents current behaviour: the pass-through filter only looks at the rectangle, not at the extent
        Step('newer update outside the extent but inside the rectangle', [vehicle(51, 101, 1, 13.9, 52.65)], expect={51}),
        Step('query again', [rectangle(13.7, 14.5, 52.6, 53.0)], expect={50}),
    ]))

    out.append(Scenario('rectangle_without_vehicles', 'a rectangle far from everything returns nothing', [
        Step('vehicles', [vehicle(60, 100, 1, *IN_BOX), vehicle(61, 100, 1, *IN_EXTENT)], expect={60}),
        Step('far away', [rectangle(20.0, 21.0, 10.0, 11.0)], expect=set()),
        Step('back to whole extent', [rectangle(*WHOLE)], expect={60, 61}),
    ]))

    out.append(Scenario('inactive_vehicle_leaves_index', 'a newer row without position removes the vehicle; stale rows cannot bring it back', [
        Step('active', [vehicle(70, 100, 1, 13.40, 52.51)], expect={70}),
        Step('cancelled (no position)', [inactive(70, 101, 1)], expect=set()),
        Step('query', [rectangle(*DEFAULT_RECT)], expect=set()),
        Step('stale position', [vehicle(70, 100, 9, 13.40, 52.51)], expect=set()),
        Step('query again', [rectangle(*DEFAULT_RECT)], expect=set()),
        Step('genuinely newer position', [vehicle(70, 102, 1, 13.41, 52.51)], expect={70}),
        Step('query once more', [rectangle(*DEFAULT_RECT)], expect={70}),
    ]))

    out.append(Scenario('state_is_ignored', 'documents current behaviour: only 0,0 placeholders remove a vehicle, the state column is not read', [
        Step('active', [vehicle(80, 100, 1, 13.40, 52.51)], expect={80}),
        Step('state 3 but real coordinates', [vehicle(80, 101, 1, 13.41, 52.51, state=3)], expect={80}),
        Step('query', [rectangle(*DEFAULT_RECT)], expect={80}),
    ]))

    out.append(Scenario('extent_corners', 'vehicles on the extent boundary are indexed and found', [
        Step('corners and centre', [vehicle(90, 100, 1, 13.0, 52.3), vehicle(91, 100, 1, 13.8, 52.3),
                                    vehicle(92, 100, 1, 13.0, 52.7), vehicle(93, 100, 1, 13.8, 52.7),
                                    vehicle(94, 100, 1, 13.4, 52.5)], expect={94}),  # only the centre is in the default rectangle
        Step('rectangle = extent', [rectangle(*WHOLE)], expect={90, 91, 92, 93, 94}),
        Step('rectangle larger than extent', [rectangle(12.0, 14.0, 52.0, 53.0)], expect={90, 91, 92, 93, 94}),
    ]))

    # many vehicles in one cell, half of them move away: exercises removal from a cell's member list
    ids = list(range(1000, 1060))
    spawn = [vehicle(i, 100, 1, 13.405 + (i - 1000) * 1e-5, 52.505) for i in ids]
    moved = [vehicle(i, 101, 1, 13.505 + (i - 1000) * 1e-5, 52.605) for i in ids if i % 2 == 0]
    out.append(Scenario('many_in_one_cell_half_move', 'cell membership stays consistent when many vehicles leave one cell', [
        Step('spawn 60 in one cell (inside the default rectangle)', spawn, expect=set(ids)),
        Step('even ids move to another cell', moved, expect=set()),
        Step('old cell', [rectangle(13.40, 13.41, 52.50, 52.51)], expect={i for i in ids if i % 2}),
        Step('new cell', [rectangle(13.50, 13.51, 52.60, 52.61)], expect={i for i in ids if i % 2 == 0}),
        Step('both', [rectangle(13.40, 13.51, 52.50, 52.61)], expect=set(ids)),
    ]))
    return out


# --------------------------------------------------------------------------------------------------------------------
# Runners
# --------------------------------------------------------------------------------------------------------------------
def selfcheck(scs):
    """Run every scenario through the model only and compare with the hand-written expectations."""
    problems = []
    for sc in scs:
        model = Model()
        for st in sc.steps:
            got = {r['ID'] for r in model.run(st.rows)}
            if st.expect is not None and got != st.expect:
                problems.append(f'{sc.name} / {st.label}: model says {sorted(got)}, hand-written expectation {sorted(st.expect)}')
    return problems


def run_scenario(sc, make_live):
    model, problems = Model(), []
    with make_live() as live:
        for st in sc.steps:
            expected = model.run(st.rows)
            actual = live.roundtrip(st.rows)
            problems += [f'{st.label}: {p}' for p in compare(expected, actual)]
            if st.expect is not None:
                ids = {r['ID'] for r in actual}
                if ids != st.expect:
                    problems.append(f'{st.label}: returned ids {sorted(ids)}, expected {sorted(st.expect)}')
    return problems


REPLAY_RECTANGLES = {
    3: (13.2, 13.5, 52.4, 52.6),
    8: DEFAULT_RECT,
    12: WHOLE,
    16: (13.7, 14.5, 52.6, 53.0),   # partly outside the extent
    20: (13.375, 13.43, 52.485, 52.54),
    25: (20.0, 21.0, 10.0, 11.0),   # nowhere near the data
    30: (13.3, 13.45, 52.45, 52.55),
}


def run_replay(path, make_live):
    """Replay a recorded feed (e.g. vbb_updates.jsonl) batch by batch, changing the rectangle on a schedule."""
    by_batch = {}
    for line in Path(path).read_text().splitlines():
        if line.strip():
            row = json.loads(line)
            if row['ID'] != ACK_ID:
                by_batch.setdefault(row['BATCH'], []).append(_row(**row))
    model, problems, emitted = Model(), [], 0
    with make_live() as live:
        for batch in sorted(by_batch):
            rows = by_batch[batch]
            if batch in REPLAY_RECTANGLES:
                rows = [rectangle(*REPLAY_RECTANGLES[batch])] + rows
            expected = model.run(rows)
            actual = live.roundtrip(rows)
            emitted += len(actual)
            problems += [f'batch {batch}: {p}' for p in compare(expected, actual)]
        expected = model.run([rectangle(*WHOLE)])
        actual = live.roundtrip([rectangle(*WHOLE)])
        problems += [f'final whole-extent query: {p}' for p in compare(expected, actual)]
    return problems, len(by_batch), emitted


def run_stress(count, make_live):
    """Many rectangle queries in a row: every one must return the same vehicles (probes the per-query result buffer)."""
    rows = [vehicle(i, 100, 1, 13.1 + (i % 60) * 0.01, 52.35 + (i % 30) * 0.01) for i in range(100, 300)]
    model, problems = Model(), []
    with make_live() as live:
        live.roundtrip(rows)
        model.run(rows)
        for n in range(count):
            q = [rectangle(*WHOLE)]
            problems += [f'query {n}: {p}' for p in compare(model.run(q), live.roundtrip(q))]
            if problems:
                break
    return problems


# --------------------------------------------------------------------------------------------------------------------
# Fake NES (for --simulate): exercises serialisation, ordering and comparison code without NES
# --------------------------------------------------------------------------------------------------------------------
class SimLive:
    rng = random.Random(1)

    def __init__(self):
        self.model = Model()

    def __enter__(self):
        return self

    def __exit__(self, *_):
        pass

    def roundtrip(self, rows):
        out = []
        for row in json.loads(json.dumps(rows)):  # same JSON round trip as the wire
            produced = self.model.step(row) if row['ID'] != ACK_ID else []
            if row['ID'] == RECT_ID:
                self.rng.shuffle(produced)  # a rectangle query makes no ordering promise
            out += [{f: (round(r[f], 9) if f in ('LON', 'LAT') else r[f]) for f in OUTPUT_FIELDS} for r in produced]
        return out


# --------------------------------------------------------------------------------------------------------------------
# Real NES
# --------------------------------------------------------------------------------------------------------------------
class Live:
    """One deployed QGridIndexTest.yaml query with a TCP source we feed and a file sink we read.

    All queries of a run share one listening socket (one port): a port that has already carried a connection is known
    to be reachable from the container, whereas a brand-new port can be refused for a moment (WSL2 / Docker Desktop port
    forwarding). If the source still reports 'Connection refused', the query is resubmitted a few times.
    """

    MAX_ATTEMPTS = 4

    def __init__(self, container, here, root, command, yaml, listener, connect_timeout=60):
        self.container, self.here, self.root, self.command, self.yaml = container, here, root, command, yaml
        self.listener, self.connect_timeout = listener, connect_timeout
        self.batch = 0
        self.offset = 0
        self.pending = b''
        self.header_seen = False
        self.connection = None
        self.query_id = None

    def __enter__(self):
        base = self.root / 'Output' / 'vbb' / 'gridtest'
        base.mkdir(parents=True, exist_ok=True)
        self.directory = tempfile.TemporaryDirectory(prefix='run-', dir=base)
        stage = Path(self.directory.name)
        self.sink = stage / 'results.jsonl'
        try:
            config = self.yaml.safe_load((self.here / 'QGridIndexTest.yaml').read_text())
            config['physical'][0]['source_config']['socket_port'] = str(self.listener.getsockname()[1])
            container_stage = Path('/workspace') / stage.relative_to(self.root)
            config['sinks'][0]['config']['file_path'] = str(container_stage / 'results.jsonl')
            path = stage / 'QGridIndexTest.yaml'
            path.write_text(self.yaml.safe_dump(config, sort_keys=False))
            self.cli = ['docker', 'exec', self.container, '/workspace/build-main-meos/nes-frontend/apps/nes-cli',
                        '-t', str(container_stage / path.name)]
            for attempt in range(1, self.MAX_ATTEMPTS + 1):
                self.query_id = self.command(self.cli + ['start'])
                print(f'    query {self.query_id} submitted (attempt {attempt}), waiting for the NES source to connect ...',
                      flush=True)
                if self._wait_for_source():
                    break
                print('    the source was refused; stopping that query and trying again', flush=True)
                self._stop_query()
                time.sleep(2.0)
            else:
                raise RuntimeError(self.diagnose(f'the NES source was refused in all {self.MAX_ATTEMPTS} attempts'))
            self.connection.settimeout(20)
            return self
        except BaseException:
            self.__exit__(None, None, None)
            raise

    def _wait_for_source(self):
        """True once NES has connected; False if the source reported 'Connection refused'; raises on any other failure."""
        self.listener.settimeout(1.0)
        deadline = time.monotonic() + self.connect_timeout
        next_status = 0.0
        while True:
            try:
                self.connection, _ = self.listener.accept()
                return True
            except socket.timeout:
                pass
            now = time.monotonic()
            if now >= next_status:
                next_status = now + 2
                statuses, errors = self.status()
                if any(st in ('Failed', 'Unreachable', 'Error') for st in statuses):
                    if 'Connection refused' in errors:
                        return False
                    raise RuntimeError(self.diagnose('the query failed before its source connected'))
            if now >= deadline:
                raise TimeoutError(self.diagnose(f'the NES source did not connect within {self.connect_timeout}s'))

    def _stop_query(self):
        try:
            self.command(self.cli + ['stop', self.query_id])
        except Exception:  # a failed query may already be gone
            pass

    def __exit__(self, *_):
        if self.connection:
            self.connection.close()
            self.connection = None
        try:
            if self.query_id:
                self.command(self.cli + ['stop', self.query_id])
        finally:
            self.directory.cleanup()

    def status(self):
        """(list of query_status values, concatenated error texts); empty if the status call itself fails."""
        try:
            states = json.loads(self.command(self.cli + ['status', self.query_id]))
            return [st.get('query_status', '') for st in states], ' '.join(st.get('error', '') for st in states)
        except Exception:  # polling must never hide the real problem
            return [], ''

    def diagnose(self, reason):
        info = [reason]
        for label, args in (('query status', self.cli + ['status', self.query_id]),
                            ('worker log (last 60 lines)', ['docker', 'logs', '--tail', '60', self.container])):
            try:
                info.append(f'--- {label} ---\n{self.command(args)}')
            except Exception as error:  # diagnostics must never hide the original failure
                info.append(f'--- {label} --- unavailable ({error})')
        return '\n'.join(info)

    def roundtrip(self, rows, timeout=30):
        """Send rows plus an acknowledgement row; return everything NES emitted before the acknowledgement came back."""
        self.batch += 1
        payload = ''.join(json.dumps(r) + '\n' for r in [*rows, ack(self.batch)])
        self.connection.sendall(payload.encode())
        collected = []
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if self.sink.exists():
                with self.sink.open('rb') as stream:
                    stream.seek(self.offset)
                    chunk = stream.read()
                    self.offset = stream.tell()
                self.pending += chunk
                lines = self.pending.split(b'\n')
                self.pending = lines.pop()
                done = False
                for line in lines:
                    if not line.strip():
                        continue
                    if not self.header_seen:
                        self.header_seen = True
                        if not line.decode().startswith('ID:UINT64'):
                            raise ValueError(f'unexpected sink header: {line!r}')
                        continue
                    row = json.loads(line)
                    if row['ID'] == ACK_ID:
                        done |= row['BATCH'] == self.batch
                    else:
                        collected.append(row)
                if done:
                    return collected
            time.sleep(0.05)
        raise TimeoutError(self.diagnose(f'no acknowledgement for batch {self.batch} within {timeout}s'))


def preflight(container, listener, attempts=20):
    """Open a plain TCP connection from inside the worker container to our listener, the same path the NES source uses.
    This also gives the port forwarding time to notice the new port before the first query needs it."""
    import subprocess
    port = listener.getsockname()[1]
    for attempt in range(1, attempts + 1):
        result = subprocess.run(['docker', 'exec', container, 'bash', '-c', f'exec 3<>/dev/tcp/host.docker.internal/{port}'],
                                capture_output=True, text=True, timeout=15)
        if result.returncode == 0:
            listener.settimeout(2.0)
            try:
                listener.accept()[0].close()
            except socket.timeout:
                pass
            return attempt
        time.sleep(0.5)
    raise RuntimeError(f'the worker container cannot reach host.docker.internal:{port} (listener on this machine).\n'
                       f'Last error: {result.stderr.strip() or result.stdout.strip() or result.returncode}')


# --------------------------------------------------------------------------------------------------------------------
def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--model-only', action='store_true', help='only check the test expectations against the model')
    parser.add_argument('--simulate', action='store_true', help='use a fake NES built from the model')
    parser.add_argument('--only', help='run a single scenario by name')
    parser.add_argument('--replay', type=Path, help='recorded feed (JSON lines with ID,TS,UPDATE_TS,BATCH,STATE,LON,LAT,DELAY_S)')
    parser.add_argument('--connect-timeout', type=int, default=60, help='seconds to wait for the NES source to connect')
    parser.add_argument('--stress', type=int, default=0, help='number of consecutive rectangle queries (default: skipped)')
    args = parser.parse_args()

    scs = [s for s in scenarios() if args.only in (None, s.name)]
    if not scs:
        parser.error(f'no scenario named {args.only!r}')

    bad = selfcheck(scs)
    for problem in bad:
        print('TEST BUG  ', problem)
    if bad:
        return 2
    print(f'model matches the hand-written expectations in {len(scs)} scenarios')
    if args.model_only:
        return 0

    exit_code, stack = 0, None
    if args.simulate:
        make_live, container = SimLive, None
    else:
        from contextlib import ExitStack
        import yaml
        from serve import HERE, ROOT, command, worker
        stack = ExitStack()
        container = stack.enter_context(worker(single_thread=True))
        listener = socket.socket()
        stack.callback(listener.close)
        listener.bind(('127.0.0.1', 0))
        listener.listen(5)
        print(f'NES worker: {container[:12]}, test listener on port {listener.getsockname()[1]}')
        tries = preflight(container, listener)
        print(f'container -> host connection works (needed {tries} attempt(s))')
        make_live = lambda: Live(container, HERE, ROOT, command, yaml, listener, args.connect_timeout)  # noqa: E731

    try:
        for sc in scs:
            started = time.monotonic()
            problems = run_scenario(sc, make_live)
            status = 'PASS' if not problems else ('WARN' if sc.soft else 'FAIL')
            print(f'{status}  {sc.name}  ({time.monotonic() - started:.1f}s)  - {sc.doc}')
            for problem in problems:
                print('        ', problem)
            if problems and not sc.soft:
                exit_code = 1
        if args.replay:
            problems, batches, emitted = run_replay(args.replay, make_live)
            print(f'{"PASS" if not problems else "FAIL"}  replay of {batches} batches ({emitted} rows emitted)')
            for problem in problems[:20]:
                print('        ', problem)
            exit_code |= bool(problems)
        if args.stress:
            problems = run_stress(args.stress, make_live)
            print(f'{"PASS" if not problems else "FAIL"}  {args.stress} consecutive rectangle queries')
            for problem in problems[:5]:
                print('        ', problem)
            exit_code |= bool(problems)
    finally:
        if stack:
            stack.close()
    return exit_code


if __name__ == '__main__':
    sys.exit(main())
