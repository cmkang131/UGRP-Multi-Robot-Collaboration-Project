#!/bin/bash
# stop leftover teacher t91 batch and preplay batch (keep pn2 runs)
kill 7569 7570 11836 11840 2>/dev/null
sleep 1
# children: preplay jobs and teacher jobs
for p in $(pgrep -f 'run_eval_one2.sh preplay'); do kill $p 2>/dev/null; done
for p in $(pgrep -f 'out-preplay/'); do kill $p 2>/dev/null; done
for p in $(pgrep -f 'run_solo_grasp_act_teacher.*t91-'); do kill $p 2>/dev/null; done
for p in $(pgrep -f 'replay_python'); do kill $p 2>/dev/null; done
sleep 3
echo "remaining teacher: $(pgrep -f 'run_solo_grasp_act_teacher' | wc -l)  preplay: $(pgrep -f 'out-preplay' | wc -l)  pn2: $(pgrep -f 'out-pn2' | wc -l)"
uptime
