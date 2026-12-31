"""Replays a recorded dataset (TestDatasets-BerlinMobility) through the running NES query."""
import csv
import json
from collections import Counter, defaultdict
from pathlib import Path

STATE_NAMES = {1: 'active', 2: 'cancelled', 3: 'stale', 4: 'unsupported', 5: 'no_position'}
FLAGS = ('nes_late', 'nes_in_region', 'nes_late_in_region')


def read_csv(path):
    with open(path, newline='', encoding='utf-8') as stream:
        reader = csv.reader(stream)
        header = [column.split(':')[0] for column in next(reader)]
        for row in reader:
            yield dict(zip(header, row))


class Replay:
    def __init__(self, folder, reference_rect='R1_center'):
        folder = Path(folder)
        self.dataset = folder.name
        self.reference_rect = reference_rect
        self.batches = defaultdict(list)
        with open(folder / 'vbb_updates.jsonl', encoding='utf-8') as stream:
            for line in stream:
                if line.strip():
                    row = json.loads(line)
                    if row['ID'] != 0:
                        self.batches[row['BATCH']].append(row)
        self.order = sorted(self.batches)
        self.position = 0
        self.trips = {int(r['id']): r for r in read_csv(folder / 'trips.csv')}
        self.reference = {int(r['batch']): (int(r['vehicles']), int(r['late']))
                          for r in read_csv(folder / 'reference_counts.csv')
                          if r['rect'] == reference_rect}

    @property
    def finished(self):
        return self.position >= len(self.order)

    def step(self, pipeline, output, bbox):
        if self.finished:
            return False
        batch = self.order[self.position]
        self.position += 1
        rows = self.batches[batch]
        at = rows[0]['TS']
        pipeline.send([{k: v for k, v in r.items() if k != 'BATCH'} for r in rows], at)

        accepted = {i: r for i, r in pipeline.results.items() if r['BATCH'] == pipeline.batch}
        sent = {r['ID']: r for r in rows}
        features = []
        for vehicle_id, result in accepted.items():
            row = sent.get(vehicle_id)
            if row is None or result['STATE'] != 1:
                continue
            trip = self.trips.get(vehicle_id, {})
            properties = {
                'id': vehicle_id,
                'trip_id': trip.get('trip_id'),
                'service_date': trip.get('service_date'),
                'line': trip.get('line', '?'),
                'next_stop': '–',
                'delay_s': row['DELAY_S'],
                'update_age_s': row['TS'] - row['UPDATE_TS'],
            }
            for flag in FLAGS:
                properties[flag] = result[flag.upper()] is True
            features.append({'type': 'Feature',
                             'geometry': {'type': 'Point', 'coordinates': [row['LON'], row['LAT']]},
                             'properties': properties})

        counts = {flag: sum(f['properties'][flag] for f in features) for flag in FLAGS}
        state_counts = dict(Counter(STATE_NAMES.get(r['STATE'], str(r['STATE'])) for r in accepted.values()))
        expected = self.reference.get(batch)
        got = (counts['nes_in_region'], counts['nes_late_in_region'])
        check = 'no reference' if expected is None else ('OK' if got == expected else f'MISMATCH, expected {expected}')
        print(f'Replay {self.dataset} batch {batch}/{self.order[-1]}: {len(features)} vehicles; '
              f'{self.reference_rect} vehicles/late {got} — {check}', flush=True)

        data = {
            'type': 'FeatureCollection',
            'metadata': {
                'source': 'VBB (CC BY 4.0), recorded 16.10.2026',
                'replay': True,
                'dataset': self.dataset,
                'replay_batch': batch,
                'replay_batches': self.order[-1],
                'feed_timestamp': at,
                'query_engine': 'NebulaStream (continuous LatestByKey, replay)',
                'query_id': pipeline.query_id,
                'query_result_counts': counts,
                'state_counts': state_counts,
                'bbox': bbox,
            },
            'features': features,
        }
        output.mkdir(parents=True, exist_ok=True)
        temporary = output / 'latest.geojson.tmp'
        temporary.write_text(json.dumps(data, ensure_ascii=False))
        temporary.replace(output / 'latest.geojson')
        return True
