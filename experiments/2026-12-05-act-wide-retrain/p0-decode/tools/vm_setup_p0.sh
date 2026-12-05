#!/bin/bash
# Runs ON the p0 VM (Ubuntu 24.04). usage: vm_setup_p0.sh   (expects ~/p0/inputs/{wide-src,train-src}.tgz and ~/p0/tools/)
set -euo pipefail
cd ~
meta() { curl -s -H 'Metadata-Flavor: Google' http://metadata.google.internal/computeMetadata/v1/$1; }
PROJ=$(meta project/project-id); INST=$(meta instance/name); MACH=$(meta instance/machine-type | awk -F/ '{print $NF}')
echo "host: $PROJ $INST $MACH"
sudo apt-get update -qq
sudo DEBIAN_FRONTEND=noninteractive apt-get install -y -qq python3.12-venv libegl1 libgl1 libosmesa6 libglfw3 git rsync zstd >/dev/null
# sim venv, exactly as the original vm_setup.sh: requirements-sim.txt of the wide snapshot
mkdir -p ~/wide/src && tar xzf ~/p0/inputs/wide-src.tgz -C ~/wide/src
cd ~/wide/src && python3 -m venv .venv-sim && .venv-sim/bin/pip install -q -r requirements-sim.txt
.venv-sim/bin/python -c "import mujoco,numpy,cv2,PIL;print('sim venv: mujoco',mujoco.__version__,'numpy',numpy.__version__,'cv2',cv2.__version__,'PIL',PIL.__version__)"
# actor venv (CPU torch; the old VM had +cu129 of the same version, run on CPU)
cd ~ && mkdir -p train && python3 -m venv train/venv
train/venv/bin/pip install -q torch==2.13.0 torchvision==0.28.0 --index-url https://download.pytorch.org/whl/cpu
train/venv/bin/pip install -q numpy==2.5.4 pillow==13.0.0
train/venv/bin/pip install -q --no-deps "lerobot @ git+https://github.com/huggingface/lerobot.git@89236ea0f4f81a81ca566081e20dd1ff5f823cbe"
train/venv/bin/pip install -q draccus==0.11.6 safetensors==0.8.0 einops gymnasium huggingface-hub opencv-python-headless packaging requests termcolor tqdm zstandard 2>&1 | tail -3 || true
train/venv/bin/pip install -q opencv-python-headless==4.13.0.92 2>&1 | tail -2 || true
train/venv/bin/python -c "import torch,torchvision,numpy,cv2,PIL,lerobot,draccus,safetensors;print('actor venv: torch',torch.__version__,'tv',torchvision.__version__,'numpy',numpy.__version__,'cv2',cv2.__version__,'PIL',PIL.__version__,'lerobot',lerobot.__version__,'draccus',draccus.__version__,'safetensors',safetensors.__version__)"
train/venv/bin/pip freeze > ~/p0/actor-venv-freeze.txt; wide/src/.venv-sim/bin/pip freeze > ~/p0/sim-venv-freeze.txt 2>/dev/null || (cd ~/wide/src && .venv-sim/bin/pip freeze > ~/p0/sim-venv-freeze.txt)
# eval tree (same steps as the original setup_eval.sh + patch_eval_tree.py + histmask), host guard patched for this VM
rm -rf ~/eval && mkdir -p ~/eval
~/p0/tools/build_eval_tree.sh ~/p0/inputs ~/eval/src "$INST" "$MACH"
cd ~/eval/src && cp ~/p0/tools/grasp_act_wheel_snap.py /tmp/ && python3 ~/p0/tools/patch_pose.py
git init -q && git add -A && git -c user.email=a@b -c user.name=p0 commit -qm "p0 eval tree: wide-src + train-src overlay + eval patches + histmask + POSE_LOG (flag-free base)"
git rev-parse HEAD > ~/eval/BASE_SHA.txt
python3 ~/p0/tools/apply_wheel_snap.py ~/p0/tools/grasp_act_wheel_snap.py
git add -A && git -c user.email=a@b -c user.name=p0 commit -qm "p0: opt-in wheel snap flag (default off)"
git rev-parse HEAD > ~/eval/FLAG_SHA.txt; cat ~/eval/BASE_SHA.txt ~/eval/FLAG_SHA.txt; git status --porcelain | head -3
echo SETUP_DONE
