#!/usr/bin/env bash
# Keeps the owner-authorised one-week VST run (decision D-M9) alive: if scripts/vst_week_run.py
# dies unexpectedly it is started again after 30 s, and it resumes the same run from its database.
# It stops when the run has finished (exit 0), when another instance holds the lock (3), when the
# credentials are missing (2) or when a start-up condition failed (4).
# Started by the Windows scheduled task GrokHedgeFundWeekRun (see docs/operations.md section 10).
cd "$(dirname "$0")/.." || exit 1
PYTHON="${PYTHON:-/home/toaile/.venvs/grok-bingx-hedge-fund/bin/python}"
mkdir -p data/vstrun
while true; do
  "$PYTHON" -u scripts/vst_week_run.py --i-approve-vst-demo-orders >> data/vstrun/run.log 2>&1
  rc=$?
  case "$rc" in
    0|2|3|4) exit "$rc" ;;
  esac
  echo "$(date -u +%FT%TZ) vst_week_run exited with $rc; restarting in 30 s" >> data/vstrun/run.log
  sleep 30
done
