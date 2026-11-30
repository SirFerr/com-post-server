"""Check or refresh the BLE v1 test fixture in sibling repositories."""

from argparse import ArgumentParser
from pathlib import Path


SERVER = Path(__file__).resolve().parents[1]
SOURCE = Path("contracts/ble/v1.json")
TARGETS = {
    "com-post-android-app": Path("app/src/test/resources/ble/v1.json"),
    "com-post-iot": Path("test/fixtures/ble/v1.json"),
}


def main() -> int:
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("--workspace", type=Path, default=SERVER.parent)
    parser.add_argument("--write", action="store_true", help="Copy the server fixture to each client checkout")
    args = parser.parse_args()
    source = (SERVER / SOURCE).read_bytes().replace(b"\r\n", b"\n")
    mismatches = []
    for repository, relative_path in TARGETS.items():
        checkout = args.workspace / repository
        destination = checkout / relative_path
        if not checkout.is_dir():
            mismatches.append(f"Missing checkout: {checkout}")
        elif args.write:
            destination.parent.mkdir(parents=True, exist_ok=True)
            destination.write_bytes(source)
        elif not destination.is_file() or destination.read_bytes().replace(b"\r\n", b"\n") != source:
            mismatches.append(f"Outdated fixture: {destination}")
    for mismatch in mismatches:
        print(mismatch)
    return 1 if mismatches else 0


if __name__ == "__main__":
    raise SystemExit(main())
