#!/bin/bash
rm -rf ~/frames; mkdir -p ~/frames
for s in 91000 91005 91009 91007 91016 91017 91036 91002 91024 91014 91003 91010; do
  mkdir -p ~/frames/maskfin/$s
  for i in 0 15 30 40 45 50 55 60 65 80 107; do f=$(printf "%06d.jpg" $i); cp ~/eval/out-maskfin/$s/rgb/r1/$f ~/frames/maskfin/$s/ 2>/dev/null; done
done
for s in 87000 87002 87004 87007; do
  mkdir -p ~/frames/maskfin-train/$s ~/frames/teacher/$s
  for i in 0 15 30 40 45 50 55 60 65 80 107; do f=$(printf "%06d.jpg" $i); cp ~/eval/out-maskfin-train/$s/rgb/r1/$f ~/frames/maskfin-train/$s/ 2>/dev/null; done
  for i in 0 10 20 30 40 50 60 70 80 90 100 110; do f=$(printf "%06d.jpg" $i); cp <SIM_ROOT>/runs/wide1-$s/raw/review-own/$f ~/frames/teacher/$s/ 2>/dev/null; done
done
cd ~ && tar czf frames.tgz frames && ls -la frames.tgz
