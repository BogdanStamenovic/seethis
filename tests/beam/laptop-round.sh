#!/bin/bash
# beam-core's laptop round: run on archserver once the laptop runs the same main (ownbox update).
# B = the laptop's ownbox install, so this tests what Bogdan will run. Output: one JSON line per result.
set -u
cd "$(dirname "$0")/../.."
B=${E2E_B:-arch}
BD='$HOME/.local/share/ownbox/tools/seethis'
OUT=${1:-/tmp/claude-1000/bc-laptop.txt}
export E2E_B=$B E2E_B_DIR=$BD SEETHIS_BEAM_PORTS=47100-47199
{
  echo "# $(date -Is) A=$(git rev-parse --short HEAD) B=$(ssh $B "git -C $BD rev-parse --short HEAD")"
  bin/seethis doctor "$B" 2>&1 | sed 's/^/# doctor: /'
  .venv/bin/python tests/beam/e2e.py ttyjob counter term rollback tunnel clock
  E2E_TCP_ROLLBACK=restore .venv/bin/python tests/beam/e2e.py tcp-rollback
  .venv/bin/python tests/beam/handover.py
  E2E_B=$B .venv/bin/python tests/beam/picker_pty.py
} 2>&1 | tee "$OUT"
