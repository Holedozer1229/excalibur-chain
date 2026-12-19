#!/usr/bin/env python3
"""witness-zero.pyz entry point: `self-test` runs the validator suite."""
import sys

import wz_excal_validator


def main(argv):
    if len(argv) == 2 and argv[1] == "self-test":
        wz_excal_validator._run_self_tests()
        return 0
    print("Usage: witness-zero.pyz self-test", file=sys.stderr)
    return 2


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
