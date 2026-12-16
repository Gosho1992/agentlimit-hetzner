"""Offline evidence ledger verifier CLI.

Usage:
  python backend/scripts/verify_ledger.py <ledger.jsonl> --pubkey <hex>
  python backend/scripts/verify_ledger.py <ledger.jsonl> --key-path <seed-file>

Exit 0 = intact; exit 1 = tampered/broken. No backend or network required.
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from backend.evidence.ledger import SigningKey
from backend.evidence.verifier import verify_file


def main() -> int:
    parser = argparse.ArgumentParser(description="Verify an AgentLimit evidence ledger")
    parser.add_argument("ledger", help="path to the session .jsonl ledger")
    key = parser.add_mutually_exclusive_group()
    key.add_argument("--pubkey", help="Ed25519 verify key as hex")
    key.add_argument("--key-path", help="path to the 32-byte signing seed (derives pubkey)")
    args = parser.parse_args()

    pubkey = args.pubkey
    if args.key_path:
        pubkey = SigningKey.load_or_create(Path(args.key_path)).verify_key_hex

    result = verify_file(Path(args.ledger), pubkey)
    print(result.summary())
    if result.ok:
        print(f"VALID: COMPLETE - all {result.records} records checked (chain + signatures)")
    else:
        print("INVALID: verification failed")
    for error in result.errors:
        print(f"  - {error}")
    return 0 if result.ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
