import json
from pathlib import Path

# Key: ID , value: the latest update record for that ID

def get_vehicle_updates(path):


    with open(path) as stream:
        for line in stream:
            if line.strip() == "": # Skip blank lines
                continue

            record = json.loads(line) #dict

            vehicle_id = record["ID"]
            if vehicle_id == 0:
                continue #boundary row (id = 0)
            yield record

def keep_latest_version(vehicle_store, record):
    vehicle_id = record["ID"]
    update_ts = record["UPDATE_TS"]
    batch = record["BATCH"]
    current_version = (update_ts, batch)

    previous = vehicle_store.get(vehicle_id)

    if previous is None: # First occurrence of this id
        vehicle_store[vehicle_id] = record
        #hier index test
        return True

    previous_version = (previous["UPDATE_TS"], previous["BATCH"])

    if current_version > previous_version: # Newest version stays
        vehicle_store[vehicle_id] = record
        #hier index
        return True

    return False

def load_lastets_vehicle_updates(path):
    latest_by_id = {}
    for record in get_vehicle_updates(path):
        keep_latest_version(latest_by_id, record)
    return latest_by_id
def get_only_active_vehicles(vehicles_dict, only_active=True):

    if only_active:
        return [v for v in vehicles_dict.values() if v["STATE"] == 1]
    else:
        return list(vehicles_dict.values())

if __name__ == "__main__":
    path =  "Queries/VBB/data/TestDatasets-BerlinMobility/L/vbb_updates.jsonl"
    latest_updates = load_lastets_vehicle_updates(path)


    print(f"Loaded {len(latest_updates)} latest vehicle updates")
    #print(latest_updates)

    active_vehicles = get_only_active_vehicles(latest_updates)
    print(f"Active Vehicles: {len(active_vehicles)}")