#!/bin/bash
# Runs on the gcp4 L4 VM. Sets up the wide-start recording source and the sim venv.
set -euo pipefail
mkdir -p ~/ugrp-sim/runs ~/wide/src
cd ~/wide/src
tar xzf ~/wide-src.tgz
git init -q && git add -A && git -c user.email=a@b -c user.name=ugrp commit -qm "snapshot 46eaa9594 (claude/act-wide-start)"
cp ~/wide-train.json ~/wide-eval.json ~/wide/
sudo apt-get update -qq && sudo DEBIAN_FRONTEND=noninteractive apt-get install -y -qq python3.12-venv libegl1 libgl1 libosmesa6 libglfw3 >/dev/null
python3 -m venv .venv-sim
.venv-sim/bin/pip install -q -r requirements-sim.txt
.venv-sim/bin/python -c "import mujoco,numpy,cv2;print('mujoco',mujoco.__version__)"
echo SETUP_DONE
