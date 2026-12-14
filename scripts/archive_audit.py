"""Archive Integrity Auditor & Retry Queue Recovery Tool."""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from archive.audit_archiver import ARCHIVE_ROOT, process_r2_retry_queue, verify_archive_payload


def audit_all_archives(archive_root: Path = ARCHIVE_ROOT) -> dict:
    files = sorted(
        p for p in archive_root.rglob("*.json")
        if "_retry_queue" not in p.parts and "_telegram_retry_queue" not in p.parts
    )
    valid = 0
    invalid = []
    for f in files:
        try:
            obj = json.loads(f.read_text(encoding="utf-8"))
            ok, msg = verify_archive_payload(obj)
            if ok:
                valid += 1
            else:
                invalid.append({"path": str(f), "error": msg})
        except Exception as exc:
            invalid.append({"path": str(f), "error": f"{type(exc).__name__}: {exc}"})

    rq_pending = len(list((archive_root / "_retry_queue").glob("*.retry.json"))) if (archive_root / "_retry_queue").exists() else 0
    tg_pending = len(list((archive_root / "_telegram_retry_queue").glob("*.json"))) if (archive_root / "_telegram_retry_queue").exists() else 0
    return {
        "total_archive_files": len(files),
        "schema_and_checksum_valid": valid,
        "invalid_files": invalid,
        "r2_retry_queue_pending": rq_pending,
        "telegram_retry_queue_pending": tg_pending,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="Verify audit-archive integrity & recover failed uploads")
    parser.add_argument("--recover-r2", action="store_true")
    args = parser.parse_args()
    if args.recover_r2:
        print("R2 recovery:", json.dumps(process_r2_retry_queue(), indent=2))
    res = audit_all_archives()
    print(json.dumps(res, indent=2))
    if res["invalid_files"]:
        sys.exit(1)


if __name__ == "__main__":
    main()
