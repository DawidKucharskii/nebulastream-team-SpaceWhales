"""Keeps user-adjustable settings (the drawn region, more later) in memory and in settings.json."""
import copy
import json
import os
import threading
import time
from pathlib import Path


# ── Validators: one per setting. Each takes the raw value from the browser
# ── and returns a clean value, or raises ValueError/KeyError/TypeError.

def validate_region(value):
    west, east, south, north = (float(value[k]) for k in ('west', 'east', 'south', 'north'))
    if not (-180 <= west < east <= 180 and -90 <= south < north <= 90):
        raise ValueError('region corners are out of range or in the wrong order')
    return {'west': west, 'east': east, 'south': south, 'north': north}


VALIDATORS = {
    'region': validate_region,
    # Add future settings here, for example:
    # 'late_threshold_s': lambda v: max(0, int(v)),
}


class SettingsStore:
    def __init__(self, path, defaults):
        self.path = Path(path)
        self.lock = threading.Lock()
        self.version = 0                    # goes up by 1 on every change
        self.data = copy.deepcopy(defaults)
        self._load()

    def _load(self):
        """Restore saved settings at startup; keep the defaults for anything missing or broken."""
        try:
            saved = json.loads(self.path.read_text(encoding='utf-8'))
        except FileNotFoundError:
            return
        except ValueError as e:
            print(f'Ignoring unreadable {self.path.name}: {e}')
            return
        for key, value in saved.items():
            if key in VALIDATORS:
                try:
                    self.data[key] = VALIDATORS[key](value)
                except (ValueError, KeyError, TypeError) as e:
                    print(f'Ignoring invalid saved setting {key!r}: {e}')
            elif key == 'updated_at':
                self.data[key] = saved[key]

    def get(self):
        """Return (version, copy of all settings)."""
        with self.lock:
            return self.version, copy.deepcopy(self.data)

    def update(self, changes):
        """Check and apply some settings; the rest stay as they are. Saves to disk."""
        if not isinstance(changes, dict):
            raise TypeError('expected a JSON object')
        clean = {}
        for key, value in changes.items():
            if key not in VALIDATORS:
                raise ValueError(f'unknown setting: {key}')
            clean[key] = VALIDATORS[key](value)

        with self.lock:
            self.data.update(clean)
            self.data['updated_at'] = time.time()
            self.version += 1
            self._save()
            return self.version, copy.deepcopy(self.data)

    def _save(self):
        """Write to a temp file, then rename it, so settings.json is never half-written."""
        tmp = self.path.with_suffix('.json.tmp')
        tmp.write_text(json.dumps(self.data, indent=2), encoding='utf-8')
        os.replace(tmp, self.path)