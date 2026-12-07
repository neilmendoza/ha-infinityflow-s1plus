"""Turn raw probe captures (dev/captures/, gitignored) into test fixtures (tests/fixtures/, committed).

Every UUID is replaced by a stable placeholder: S1+ device ids become device-1, device-2, ...
in the order the first REST snapshot lists them; any other UUID (user, session, owner) becomes
uuid-N. MAC addresses and device names are replaced too. Only the records the replay tests
need are kept, and REST polls identical to the previous snapshot are dropped.

Usage:
    python dev/sanitize.py dev/captures/load-b-20261206-152324.jsonl[:label] [more files...]
Output goes to tests/fixtures/<label>.jsonl (default label = capture file name without timestamp).
"""

import json
import pathlib
import re
import sys

REPO = pathlib.Path(__file__).resolve().parent.parent
FIXTURES = REPO / "tests" / "fixtures"
KEEP_KINDS = {"ws_in", "rest_devices", "note", "ws_connected", "ws_disconnected"}
UUID_RE = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")
MAC_RE = re.compile(r"\b([0-9A-Fa-f]{2}[:-]){5}[0-9A-Fa-f]{2}\b")
TIMESTAMP_SUFFIX_RE = re.compile(r"-\d{8}-\d{6}$")


class Scrubber:
    def __init__(self):
        self.mapping = {}
        self.device_count = 0
        self.other_count = 0

    def register_devices(self, devices):
        for device in devices:
            device_id = device.get("id")
            if isinstance(device_id, str) and device_id not in self.mapping:
                self.device_count += 1
                self.mapping[device_id] = "device-{}".format(self.device_count)

    def _uuid(self, match):
        value = match.group(0)
        if value not in self.mapping:
            self.other_count += 1
            self.mapping[value] = "uuid-{}".format(self.other_count)
        return self.mapping[value]

    def scrub(self, obj, key=None):
        if isinstance(obj, dict): return {k: self.scrub(v, k) for k, v in obj.items()}
        if isinstance(obj, list): return [self.scrub(item) for item in obj]
        if isinstance(obj, str):
            if key == "name" and obj: return "name-scrubbed"
            if key == "mac_address": return "00:00:00:00:00:00"
            return MAC_RE.sub("00:00:00:00:00:00", UUID_RE.sub(self._uuid, obj))
        return obj


def first_device_list(records):
    result = []
    for record in records:
        if not result and record.get("kind") == "rest_devices":
            data = record.get("data")
            result = data if isinstance(data, list) else (data or {}).get("devices", [])
    return result


def sanitize(path, label=None):
    records = [json.loads(line) for line in path.read_text().splitlines() if line.strip()]
    scrubber = Scrubber()
    scrubber.register_devices(first_device_list(records))
    label = label or TIMESTAMP_SUFFIX_RE.sub("", path.stem)
    out_path = FIXTURES / "{}.jsonl".format(label)
    last_rest = None
    kept = 0
    FIXTURES.mkdir(parents=True, exist_ok=True)
    with open(out_path, "w", encoding="utf-8") as out:
        for record in records:
            kind = record.get("kind")
            keep = kind in KEEP_KINDS
            if keep and kind == "rest_devices":
                same = record.get("data") == last_rest and record.get("reason") == "poll"
                last_rest = record.get("data")
                keep = not same
            if keep:
                clean = scrubber.scrub({k: v for k, v in record.items() if k != "mono"})
                out.write(json.dumps(clean, ensure_ascii=False) + "\n")
                kept += 1
    print("{} -> {} ({} of {} records)".format(path.name, out_path.relative_to(REPO), kept, len(records)))


def main():
    if len(sys.argv) < 2:
        print(__doc__)
        sys.exit(2)
    for arg in sys.argv[1:]:
        name, _, label = arg.partition(":")
        sanitize(pathlib.Path(name), label or None)


if __name__ == "__main__":
    main()
