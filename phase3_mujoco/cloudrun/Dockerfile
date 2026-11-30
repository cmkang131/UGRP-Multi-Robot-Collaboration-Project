# Build context: the folder that cloudrun/stage.py writes (hand-over package, phase3_mujoco/, worker.py, layer.json).
# The base image is the pinned runtime the hand-over gate uses (its Python environment, actor weights and cr_task helper).
# Replace <PROJECT_ID> with the project that hosts the base image. Nothing here names a key or an account.
FROM us-docker.pkg.dev/<PROJECT_ID>/ugrp/ugrp-run@sha256:6599cdc46e1dc6b89881466279b9360ba4b2baf8853b2f2f89cce0256ee5ad26
ARG RUNTIME_HOME=/home/ubuntu
ARG RUNTIME_USER=ubuntu

USER root
WORKDIR /opt/ugrp
COPY handover/ ./handover/
COPY phase3_mujoco/ ./phase3_mujoco/
COPY worker.py layer.json ./
# run_trial.py takes handover/ as its base and looks for handover/exec; the rooms3 tree takes phase3_mujoco/exec.
# Both point at exec-repo, the simulator tree that holds harness/grasp_act_* and the native scene.
RUN ln -s /opt/ugrp/phase3_mujoco/exec-repo /opt/ugrp/handover/exec \
 && ln -s exec-repo /opt/ugrp/phase3_mujoco/exec

ENV HANDOVER_ACT_MODEL=${RUNTIME_HOME}/hybrid/gseg-actor \
    HANDOVER_SCENE_ROOT=/opt/ugrp/phase3_mujoco/exec-repo \
    ROOMS3_ROOT=/opt/ugrp/phase3_mujoco \
    PYTHONPATH=/opt/ugrp/handover:/opt/ugrp/phase3_mujoco:${RUNTIME_HOME}/hybrid/graw/pyvendor \
    MUJOCO_GL=osmesa PYOPENGL_PLATFORM=osmesa \
    HF_HUB_OFFLINE=1 TRANSFORMERS_OFFLINE=1 PYTHONDONTWRITEBYTECODE=1 \
    OMP_NUM_THREADS=1 OPENBLAS_NUM_THREADS=1 MKL_NUM_THREADS=1

# Fail the build early if the pilot's modules do not import in this environment (no key is read here).
RUN ${RUNTIME_HOME}/ugrp-cpu/bin/python -B -c "import rooms3.run_llm_episode, rooms3.llm_nim, rooms3.check_step"

ENV PATH="${RUNTIME_HOME}/ugrp-cpu/bin:${PATH}"
USER ${RUNTIME_USER}
ENTRYPOINT ["python", "-B", "/opt/ugrp/worker.py"]
