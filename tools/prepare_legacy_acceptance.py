"""Prepare isolated native-client fixtures; does not assert acceptance or unlock UI."""

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from launcher.legacy_acceptance import prepare_data


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data", type=Path, required=True, help="Fresh, separate test data directory")
    parser.add_argument("--forge-source", help="Forge 1.12.2 profile ID inside this marked test directory")
    args = parser.parse_args()
    result = prepare_data(args.data, source_pid=args.forge_source)
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
