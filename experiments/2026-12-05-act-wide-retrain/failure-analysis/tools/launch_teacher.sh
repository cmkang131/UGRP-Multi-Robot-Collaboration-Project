#!/bin/bash
cd ~
python3 -c "import json;d=json.load(open('/home/ubuntu/wide-eval.json'));print(len(d['episodes']),d['episodes'][0]['seed'],d['episodes'][-1]['seed'])"
setsid nohup bash ~/record_batch.sh /home/ubuntu/wide-eval.json 0 39 6 t91 > ~/eval/run-teacher91.log 2>&1 < /dev/null &
echo launched
