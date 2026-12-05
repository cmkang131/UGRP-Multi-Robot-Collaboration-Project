#!/bin/bash
G="gcloud --account changmin5781@gmail.com --project ugrp-sim-d-1016 compute ssh ugrp-act-l4-gcp4 --zone asia-northeast3-a --quiet --command"
for i in $(seq 1 40); do
  out=$($G 'echo $(ls ~/eval/out-pn2wide/*.done 2>/dev/null | wc -l) $(ls ~/eval/out-pn2train/*.done 2>/dev/null | wc -l) $(uptime | sed "s/.*load average: //")' 2>/dev/null | tail -1)
  echo "$(date -u +%H:%M) wide_done train_done load: $out"
  set -- $out
  if [ "${1:-0}" -ge 40 ] && [ "${2:-0}" -ge 10 ]; then echo ALLDONE; exit 0; fi
  sleep 150
done
echo TIMEOUT
