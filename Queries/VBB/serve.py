"""Local auto-refresh demo. Reuses prepare.py; exposes only map and latest data."""
import argparse
import json
import subprocess
import sys
import tempfile
import time
import gzip
from contextlib import contextmanager, nullcontext
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from urllib.request import Request, urlopen
from threading import Event, Thread
import yaml
from trip_state import reconcile
from settings_store import SettingsStore
from replay import Replay

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent.parent
REFRESH_INTERVAL_S = 1.01

DEFAULT_REGION = {'west': 13.09, 'east': 13.76, 'south': 52.33, 'north': 52.65}
settings = SettingsStore(HERE / 'settings.json', {'region': DEFAULT_REGION})

def wait_for_next_refresh(stop, started):
    """Space cycle starts below 60/minute; slow cycles never cause catch-up bursts."""
    stop.wait(max(0.0, REFRESH_INTERVAL_S - (time.monotonic() - started)))


def command(args):
    result = subprocess.run(args, capture_output=True, text=True, timeout=60)
    if result.returncode:
        raise RuntimeError((result.stdout + result.stderr)[-3000:])
    return result.stdout.strip()


@contextmanager
def worker(existing=None, single_thread=False):
    """Own one worker for the server lifetime, or borrow an existing one."""
    if existing is not None:
        yield existing
        return
    container = command(['docker', 'run', '-d', '--rm', '--entrypoint',
               '/workspace/build-main-meos/nes-single-node-worker/nes-single-node-worker',
               '-v', f'{ROOT}:/workspace', '-w', '/workspace',
               'nebulastream/nes-development:mobility-twin-main-meos',
               '--', '--grpc=0.0.0.0:8080', '--data_address=localhost:9090']
               + (['--worker.query_engine.number_of_worker_threads=1'] if single_thread else []))
    try:
        # Wait for worker readiness, without retrying query submissions.
        for attempt in range(40):
            ready = subprocess.run(['docker', 'exec', container, 'bash', '-c',
                                    'exec 3<>/dev/tcp/127.0.0.1/8080'],
                                   capture_output=True, timeout=5)
            if ready.returncode == 0:
                break
            time.sleep(0.25)
        else:
            raise RuntimeError('NES worker did not become ready')
        print(f'NES worker ready: {container[:12]}', flush=True)
        yield container
    finally:
        command(['docker', 'stop', '--timeout', '2', container])


def deploy_queries(stage, container=None):
    """Deploy NES YAML unchanged except per-snapshot input/output paths."""
    container_stage = Path('/workspace') / stage.resolve().relative_to(ROOT)
    with worker(container) as container:
        for number in (1, 2, 3):
            config = yaml.safe_load((HERE / f'Q{number}.yaml').read_text())
            config['physical'][0]['source_config']['file_path'] = str(container_stage / 'positions.jsonl')
            config['sinks'][0]['config']['file_path'] = str(container_stage / f'Q{number}.csv')
            (stage / f'Q{number}.yaml').write_text(yaml.safe_dump(config, sort_keys=False))
            cli = ['docker', 'exec', container, '/workspace/build-main-meos/nes-frontend/apps/nes-cli',
                   '-t', str(container_stage / f'Q{number}.yaml')]
            query_id = command(cli + ['start'])
            deadline = time.monotonic() + 45
            while time.monotonic() < deadline:
                states = json.loads(command(cli + ['status', query_id]))
                statuses = [s['query_status'] for s in states]
                if statuses and all(s == 'Stopped' for s in statuses):
                    break
                if any(s in ('Failed', 'Unreachable', 'Error') for s in statuses):
                    raise RuntimeError(f'NES query failed: {states}')
                time.sleep(0.25)
            else:
                raise TimeoutError(f'NES query {query_id} did not finish')


def run_queries(stage, container=None):
    """Read CSV sinks and attach their classifications to map features."""
    started = time.monotonic()
    deploy_queries(stage, container)
    data = json.loads((stage / 'positions.geojson').read_text())
    data['metadata']['bbox'] = json.loads((HERE / 'map-region.json').read_text())['bbox']
    known = {f['properties']['id'] for f in data['features']}
    counts = {}
    for number, key in enumerate(('nes_late', 'nes_in_region', 'nes_late_in_region'), 1):
        lines = (stage / f'Q{number}.csv').read_text().splitlines()
        if not lines or lines[0] != 'ID:UINT64:NOT_NULLABLE':
            raise ValueError('Unexpected NebulaStream CSV schema')
        selected = {int(line) for line in lines[1:] if line.strip()}
        if not selected <= known:
            raise ValueError('NebulaStream returned IDs outside this snapshot')
        counts[key] = len(selected)
        print(f'NES query result Q{number} ({key}): '
              f'{sorted(selected)} — {len(selected)} matching rows', flush=True)
        for feature in data['features']:
            feature['properties'][key] = feature['properties']['id'] in selected
    data['metadata']['query_engine'] = 'NebulaStream (periodic snapshot queries)'
    data['metadata']['query_result_counts'] = counts
    data['metadata']['query_cycle_ms'] = round((time.monotonic() - started) * 1000, 2)
    data['metadata']['worker_id'] = container
    (stage / 'positions.geojson').write_text(json.dumps(data, ensure_ascii=False))


def refresh(static, output, container=None, pipeline=None):
    started = time.monotonic()
    output.mkdir(parents=True, exist_ok=True)
    # Publish only a complete, successfully prepared snapshot, on the same filesystem.
    with tempfile.TemporaryDirectory(dir=output) as directory:
        stage = Path(directory)
        request = Request('https://production.gtfsrt.vbb.de/data', headers={
            'User-Agent': 'MobilityNebula-BerlinTwin/0.1 (+https://github.com/YOUR-ORG/nebulastream-team-SpaceWhales; contact: YOUR-EMAIL)',
            'Accept-Encoding': 'gzip',
        })
        with urlopen(request, timeout=20) as response:
            body = response.read()
            if response.headers.get('Content-Encoding') == 'gzip':
                body = gzip.decompress(body)
            (stage / 'realtime.pb').write_bytes(body)
            (stage / 'realtime.headers').write_text(str(response.headers))
        subprocess.run([sys.executable, str(HERE / 'prepare.py'),
                        '--static', str(static), '--realtime', str(stage / 'realtime.pb'),
                        '--headers', str(stage / 'realtime.headers'), '--output', str(stage)],
                       check=True, timeout=60, stdout=subprocess.DEVNULL)
        if pipeline is None:
            run_queries(stage, container)
        else:
            pipeline.run(stage)
        data = json.loads((stage / 'positions.geojson').read_text())
        cycle_ms = data['metadata']['query_cycle_ms']
        input_rows = data['metadata'].get('native_input_rows', len(data['features']))
        latest = output / 'latest.geojson'
        if pipeline is None:
            previous = json.loads(latest.read_text()) if latest.exists() else {}
            data = reconcile(previous, data, json.loads((stage / 'trips.json').read_text()), time.time())
        (stage / 'positions.geojson').write_text(json.dumps(data, ensure_ascii=False))
        print(f"Trip states: {data['metadata'].get('state_counts', {})}", flush=True)
        metrics = {'recorded_at': time.time(), 'feed_timestamp': data['metadata']['feed_timestamp'],
                   'worker_id': container, 'input_rows': input_rows,
                   'query_cycle_ms': cycle_ms,
                   'refresh_ms': round((time.monotonic() - started) * 1000, 2),
                   'counts': data['metadata']['query_result_counts']}
        with (output / 'evaluation.jsonl').open('a') as stream:
            stream.write(json.dumps(metrics) + '\n')
        print(f'NES evaluation: {json.dumps(metrics)}', flush=True)
        (stage / 'positions.geojson').replace(output / 'latest.geojson')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--port', type=int, default=8000)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument('--continuous', dest='continuous', action='store_true',
                      help='Default: deploy QLatest.yaml once; maintain versions inside NES over TCP')
    mode.add_argument('--snapshot', dest='continuous', action='store_false',
                      help='Comparison mode: rerun Q1-Q3 per snapshot with Python reconciliation')
    parser.set_defaults(continuous=True)
    parser.add_argument('--static', type=Path, default=ROOT / 'Output/vbb/static.zip')
    parser.add_argument('--output', type=Path, default=ROOT / 'Output/vbb/live')
    parser.add_argument('--replay', type=Path, help='Replay a recorded dataset folder instead of the live VBB feed')
    parser.add_argument('--replay-interval', type=float, default=2.0, help='Seconds between replayed batches')
    args = parser.parse_args()
    replay = None
    if args.replay:
        if not args.continuous:
            parser.error('--replay needs the continuous mode')
        if not (args.replay / 'vbb_updates.jsonl').is_file():
            parser.error(f'No vbb_updates.jsonl in {args.replay}')
        replay = Replay(args.replay)
    bbox = json.loads((HERE / 'map-region.json').read_text())['bbox']
    if not args.static.is_file():
        parser.error('Static GTFS ZIP is missing')
    output = args.output.resolve()
    if not output.is_relative_to(ROOT / 'Output/vbb'):
        parser.error('--output must be within Output/vbb for the Docker mount')

    class Handler(BaseHTTPRequestHandler):
        error = 'Waiting for first update'

        def do_GET(self):
            if self.path in ('/', '/map.html'):
                payload, mime = (HERE / 'map.html').read_bytes(), 'text/html; charset=utf-8'
            elif self.path == '/map.css':
                payload, mime = (HERE / 'map.css').read_bytes(), 'text/css; charset=utf-8'
            elif self.path == '/app.js':
                payload, mime = (HERE / 'app.js').read_bytes(), 'text/javascript; charset=utf-8'
            elif self.path == '/settings':
                payload, mime = json.dumps(settings.get()[1]).encode('utf-8'), 'application/json; charset=utf-8'
            elif self.path in ('/i18n/en.json', '/i18n/de.json'):
                payload, mime = (HERE / self.path.lstrip('/')).read_bytes(), 'application/json; charset=utf-8'
            elif self.path == '/latest.geojson':
                if Handler.error or not (output / 'latest.geojson').exists():
                    self.send_error(503, 'Refresh failed; retained snapshot is not current')
                    return
                payload = (output / 'latest.geojson').read_bytes()
                at = json.loads(payload)['metadata']['feed_timestamp']
                if not replay and not -60 <= time.time() - at <= 300:
                    self.send_error(503, 'Feed is stale; no current positions available')
                    return
                mime = 'application/geo+json'
            else:
                self.send_error(404)
                return
            self.send_response(200)
            self.send_header('Content-Type', mime)
            self.send_header('Cache-Control', 'no-store')
            self.send_header('Content-Length', str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

        def do_POST(self):
            if self.path != '/settings':
                self.send_error(404)
                return
            try:
                length = int(self.headers.get('Content-Length', 0))
                if length > 10_000:
                    raise ValueError('request too large')
                changes = json.loads(self.rfile.read(length))
                _, data = settings.update(changes)
            except (ValueError, KeyError, TypeError) as e:
                self.send_error(400, str(e))
                return
            body = json.dumps(data).encode('utf-8')
            self.send_response(200)
            self.send_header('Content-Type', 'application/json; charset=utf-8')
            self.send_header('Content-Length', str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    stop = Event()
    
    def update_loop():
        while not stop.is_set():
            started = time.monotonic()
            try:
                if replay:
                    if not replay.step(pipeline, output, bbox):
                        print('Replay finished; the map keeps the last batch. '
                              'Restart serve.py to replay again.', flush=True)
                        return
                else:
                    refresh(args.static, output, container, pipeline)
                Handler.error = None
            except Exception as error:
                Handler.error = str(error)
                print(f'Refresh failed: {error}', flush=True)
            if replay:
                stop.wait(args.replay_interval)
            else:
                wait_for_next_refresh(stop, started)

    print(f'Open http://127.0.0.1:{args.port} — VBB refresh target: every {REFRESH_INTERVAL_S:g} s '
          f'(up to {60 / REFRESH_INTERVAL_S:.1f} requests/minute); updates run independently of the map; Ctrl+C stops.', flush=True)
    try:
        from continuous import NativePipeline
        with HTTPServer(('127.0.0.1', args.port), Handler) as server, worker(single_thread=args.continuous) as container, (
                NativePipeline(container, output) if args.continuous else nullcontext()) as pipeline:
            updater = Thread(target=update_loop, name='vbb-trip-updates')
            updater.start()
            try:
                server.serve_forever()
            finally:
                stop.set()
                updater.join()
    except KeyboardInterrupt:
        pass


if __name__ == '__main__':
    main()
