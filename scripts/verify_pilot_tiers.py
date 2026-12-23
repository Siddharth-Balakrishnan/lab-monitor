"""Read-only, redacted consistency check for the local Linux pilot stores."""
from __future__ import annotations

import argparse
import json
import re
import subprocess
from collections import Counter
from pathlib import Path
from typing import Any
from uuid import UUID


def read_jsonl(path: Path) -> list[dict[str, Any]]:
    records: list[dict[str, Any]] = []
    with path.open(encoding="utf-8") as stream:
        for line_number, line in enumerate(stream, 1):
            if not line.strip():
                continue
            record = json.loads(line)
            if not isinstance(record, dict):
                raise ValueError(f"invalid JSONL object at line {line_number}")
            records.append(record)
    return records


def container_json(container: str, expression: str, device_id: str) -> Any:
    code = (
        "import json; from pathlib import Path; device="
        + repr(device_id)
        + "; "
        + expression
    )
    result = subprocess.run(
        ["docker", "exec", container, "python", "-c", code],
        check=True,
        capture_output=True,
        text=True,
    )
    return json.loads(result.stdout)


def index_events(records: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    counts = Counter(record.get("event_id") for record in records)
    if any(not isinstance(event_id, str) for event_id in counts):
        raise ValueError("an event is missing its ID")
    if any(count != 1 for count in counts.values()):
        raise ValueError("duplicate event ID in a storage tier")
    return {record["event_id"]: record for record in records}


def matching(left: dict[str, dict[str, Any]], right: dict[str, dict[str, Any]]) -> bool:
    return set(left) == set(right) and all(
        left[event_id].get(field) == right[event_id].get(field)
        for event_id in left
        for field in ("event_timestamp", "power_session_id")
    )


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data-dir", type=Path, default=Path("/var/lib/lab-monitor"))
    parser.add_argument("--node-container", default="lab-monitor-pilot-node-linux-1")
    parser.add_argument("--central-container", default="lab-monitor-pilot-central-1")
    args = parser.parse_args()

    config = json.loads((args.data_dir / "config.json").read_text(encoding="utf-8"))
    device_id = str(UUID(config["device_id"]))
    laboratory_id = config["laboratory_id"]
    if not isinstance(laboratory_id, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}", laboratory_id):
        raise ValueError("invalid laboratory ID in local configuration")
    agent_records = read_jsonl(args.data_dir / "events.jsonl")
    node_records = container_json(
        args.node_container,
        "paths=sorted(Path('/data/devices/'+device+'/events').glob('*.jsonl')); print(json.dumps([json.loads(line) for path in paths for line in path.read_text(encoding='utf-8').splitlines() if line.strip()]))",
        device_id,
    )
    central_records = container_json(
        args.central_container,
        f"paths=sorted(Path('/data/laboratories/{laboratory_id}/devices/'+device+'/events').glob('*.jsonl')); print(json.dumps([json.loads(line) for path in paths for line in path.read_text(encoding='utf-8').splitlines() if line.strip()]))",
        device_id,
    )
    node_state = container_json(
        args.node_container,
        "print(Path('/data/forwarding-state/state.json').read_text(encoding='utf-8'))",
        device_id,
    )
    agent_state = json.loads((args.data_dir / "sync-state.json").read_text(encoding="utf-8"))

    tiers = {
        "agent": index_events(agent_records),
        "node": index_events(node_records),
        "central": index_events(central_records),
    }
    report = {
        name: {"count": len(records), "unique_ids": len(indexed)}
        for name, (records, indexed) in {
            "agent": (agent_records, tiers["agent"]),
            "node": (node_records, tiers["node"]),
            "central": (central_records, tiers["central"]),
        }.items()
    }
    print(json.dumps(report, indent=2))
    print("agent_node_ids_timestamps_sessions_match=" + str(matching(tiers["agent"], tiers["node"])).lower())
    print("node_central_ids_timestamps_sessions_match=" + str(matching(tiers["node"], tiers["central"])).lower())
    print("agent_pending=" + str(len(set(tiers["agent"]) - set(agent_state["acknowledged_event_ids"]))))
    print("node_pending_central=" + str(len(set(tiers["node"]) - set(node_state["acknowledged_event_ids"]))))
    all_match = matching(tiers["agent"], tiers["node"]) and matching(tiers["node"], tiers["central"])
    no_pending = not (set(tiers["agent"]) - set(agent_state["acknowledged_event_ids"])) and not (
        set(tiers["node"]) - set(node_state["acknowledged_event_ids"])
    )
    return 0 if all_match and no_pending else 1


if __name__ == "__main__":
    raise SystemExit(main())
