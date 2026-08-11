#!/usr/bin/env bash
# Runs every Phase 1-4 test suite and prints a combined summary.
# Simplest possible regression check - run this before/after any change.
set -uo pipefail
cd "$(dirname "$0")"

TESTS=(
    "tests/test_phase1.py"
    "tests/test_tools.py"
    "tests/test_agent_loop.py"
    "tests/test_review.py"
)

pass=0
fail=0

for t in "${TESTS[@]}"; do
    echo "=== $t ==="
    if python3 "$t" > /tmp/threshold_test_output.log 2>&1; then
        echo "PASS"
        pass=$((pass+1))
    else
        echo "FAIL - output:"
        cat /tmp/threshold_test_output.log
        fail=$((fail+1))
    fi
    echo
done

echo "============================"
echo "Results: $pass passed, $fail failed (of ${#TESTS[@]} suites)"
echo "============================"

if [ "$fail" -gt 0 ]; then
    exit 1
fi
