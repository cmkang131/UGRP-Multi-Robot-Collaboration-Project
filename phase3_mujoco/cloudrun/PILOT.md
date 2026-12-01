# rooms3 physical pilot on Cloud Run (six runs)

Six physical planner episodes on the three-box map (seed 3): structures leader, per_robot and mission, each at failure
probability 0 and 0.2. The six runs are six Cloud Run tasks of one execution (`--tasks=6`, `--max-retries=0`). Each task uses
a real NVIDIA NIM model through `rooms3/llm_nim.py`, and its results go to a bucket.

Placeholders (replace each one; none is stored in this repository):

| Placeholder | Meaning |
|---|---|
| `<PROJECT_ID>` | the Google Cloud project that hosts the base image, Artifact Registry, Cloud Run and the bucket |
| `<REGION>` | the Cloud Run region, for example `us-central1` |
| `<TAG>` | an image tag for this pilot, for example `pilot-1` |
| `<DIGEST>` | the image digest that `<TAG>` resolves to (step 3) |
| `<IMAGE>` | the image pinned by digest: `us-docker.pkg.dev/<PROJECT_ID>/ugrp/rooms3-llm@<DIGEST>` (step 3) |
| `<HANDOVER_DIR>` | the root of the hand-over package (the `phase3_boxnet/handover` tree at commit d795d501). It is not in this repository. |
| `<STAGE_DIR>` | a new local folder for the build context |
| `<KEY_FILE>` | the local file that holds the NIM API key (one line). Keep it out of the repository. |
| `<SECRET_NAME>` | the Secret Manager secret that holds the key, for example `rooms3-nim-key` |
| `<SERVICE_ACCOUNT>` | the service account the job runs as; it needs `roles/secretmanager.secretAccessor` and bucket write access |
| `<BUCKET>` | the bucket for results (no `gs://`) |
| `<MODEL>` | the NIM model id the pilot uses (`ROOMS3_MODEL`); fixed before the run |
| `<RPM>` | `UGRP_NIM_RPM` for each task: the requests per minute one task may send (default 32) |
| `<PARALLELISM>` | how many tasks run at once (6 if the quota allows; 3 runs them in two waves) |
| `<EXECUTION>` | the execution name printed by step 6 (`rooms3-llm-pilot-<suffix>`) |
| `<LOCAL_RESULTS>` | a new local folder for the fetched results |

Job name: `rooms3-llm-pilot` (the worker refuses any other name). Image: `us-docker.pkg.dev/<PROJECT_ID>/ugrp/rooms3-llm`.

## Local steps (no cloud, no network)

1. Run the offline tests from the repository root. Neither command calls a model or opens a socket.

   ```
   (cd phase3_mujoco && python3 -B -m unittest rooms3.tests.test_llm_nim rooms3.tests.test_run_llm_episode -v)
   (cd phase3_mujoco/cloudrun && python3 -B -m unittest test_cloudrun -v)
   ```

2. Stage the build context. It copies `rooms3/`, `exec-repo/`, the hand-over package and the worker into a new
   folder, and writes `layer.json` with the sha256 of every file. It skips test folders and key-like file names.

   ```
   python3 phase3_mujoco/cloudrun/stage.py --handover <HANDOVER_DIR> --out <STAGE_DIR>
   ```

## Server-operator steps

Run these with the project set (`gcloud config set project <PROJECT_ID>`) and the job's region.

3. Build and push the image with Cloud Build, then read its digest. First, in `<STAGE_DIR>/Dockerfile`, replace
   `<PROJECT_ID>` in the `FROM` line with the project that hosts the base image. Only the staged copy changes; the
   repository keeps the placeholder.

   ```
   gcloud builds submit <STAGE_DIR> --config=<STAGE_DIR>/cloudbuild.yaml \
     --substitutions=_IMAGE=us-docker.pkg.dev/<PROJECT_ID>/ugrp/rooms3-llm:<TAG> --project=<PROJECT_ID>
   gcloud artifacts docker images describe us-docker.pkg.dev/<PROJECT_ID>/ugrp/rooms3-llm:<TAG> \
     --project=<PROJECT_ID> --format='value(image_summary.digest)'
   ```

   Use `us-docker.pkg.dev/<PROJECT_ID>/ugrp/rooms3-llm@<DIGEST>` (the digest with its `sha256:` prefix) as `<IMAGE>`
   from here on. The worker refuses an image that is not pinned by digest.

4. Create the secret from the key file. Run this where `<KEY_FILE>` is. gcloud reads the file; the key is not printed,
   echoed or put on the command line.

   ```
   gcloud secrets create <SECRET_NAME> --project=<PROJECT_ID> --replication-policy=automatic --data-file=<KEY_FILE>
   gcloud secrets add-iam-policy-binding <SECRET_NAME> --project=<PROJECT_ID> \
     --member=serviceAccount:<SERVICE_ACCOUNT> --role=roles/secretmanager.secretAccessor
   ```

   If the secret already exists, add a version instead: `gcloud secrets versions add <SECRET_NAME> --project=<PROJECT_ID> --data-file=<KEY_FILE>`.

5. Create the job. It has six tasks, no retries and a 7200 s task limit. The key is mounted as the file
   `/secrets/nim/key`. `NIM_KEY_FILE` gives its path to the episode process, which reads the key. The worker itself never
   opens it.

   ```
   gcloud run jobs deploy rooms3-llm-pilot --project=<PROJECT_ID> --region=<REGION> \
     --image=<IMAGE> --tasks=6 --parallelism=<PARALLELISM> --max-retries=0 --task-timeout=7200s \
     --cpu=2 --memory=6Gi --service-account=<SERVICE_ACCOUNT> \
     --set-env-vars=ROOMS3_IMAGE=<IMAGE>,RESULT_BUCKET=<BUCKET>,MODEL=<MODEL>,NIM_KEY_FILE=/secrets/nim/key,SEED=3,UGRP_NIM_RPM=<RPM> \
     --set-secrets=/secrets/nim/key=<SECRET_NAME>:latest
   ```

   The six cells come from the task index, in this order: leader at 0, leader at 0.2, per_robot at 0,
   per_robot at 0.2, mission at 0, mission at 0.2. Nothing else varies between tasks. Their result folders are
   `leader-p00`, `leader-p20`, `per_robot-p00`, `per_robot-p20`, `mission-p00` and `mission-p20` (the number is the
   failure probability in percent).

   To run other cells, set `PILOT_CELLS` on the job: one `structure:fail_p` per task, in task order. The value has commas,
   so give it gcloud's alternate delimiter (`gcloud topic escaping`, checked against the local gcloud help only):
   `--set-env-vars=^@^PILOT_CELLS=leader:0,leader:0,per_robot:0,per_robot:0,mission:0,mission:0` with `--tasks=6`. The
   list needs one item per task. A cell listed twice gets letter folders (`leader-p00-a`, `leader-p00-b`), so the
   results do not overwrite each other. `PILOT_CELLS` cannot be combined with `STRUCTURE` or `FAIL_P`. Unset, the six
   cells above are used.

6. Execute the six tasks and wait for them (about 2 h at most; each task stops itself at 5400 s).

   ```
   gcloud run jobs execute rooms3-llm-pilot --project=<PROJECT_ID> --region=<REGION> --wait
   gcloud run jobs executions list --job=rooms3-llm-pilot --project=<PROJECT_ID> --region=<REGION> --limit=1 \
     --format='value(metadata.name)'
   ```

   Use `--async` instead of `--wait` if you prefer to poll. Note the execution name for step 7.

7. Fetch the results and check each task's marker.

   ```
   gcloud storage cp -r gs://<BUCKET>/rooms3-llm/<EXECUTION> <LOCAL_RESULTS>/
   python3 -c "import json,sys; m=json.load(open(sys.argv[1])); print(m['cell'], m.get('driver_status'), m.get('completed'), m.get('rounds_used'), m.get('sim_s'), 'task', m['task_exit'], 'uploaded', m['uploaded'], m.get('worker_error', ''))" <LOCAL_RESULTS>/<EXECUTION>/<cell>/meta.json
   zstd -dc <LOCAL_RESULTS>/<EXECUTION>/<cell>/full.tar.zst | tar -tf - | sed -n '1,5p'
   zstd -dc <LOCAL_RESULTS>/<EXECUTION>/<cell>/full.tar.zst | tar -xf - -C <LOCAL_RESULTS>/<EXECUTION>/
   ```

   Run the two `zstd` lines for each cell. The archive holds the cell folder, so its entries start with `<cell>/`; the
   extraction puts the folder back beside its `meta.json`. If the listing shows other names, stop before extracting.

   Each unpacked cell folder holds `episode.json` (status, rounds, totals, sim time, per-round physical outcomes),
   `rounds/round-NN.json`, `steps/round-NN-step-K.json`, `initial.json`, `driver.log` and the camera frames.
   Task exit 0 means a completed or incomplete episode. Task exit 2 means an error (read `driver.log`). Task exit 98
   means the upload failed.

8. Optional, after the pilot: disable the key version so the job cannot read it again.

   ```
   gcloud secrets versions disable latest --secret=<SECRET_NAME> --project=<PROJECT_ID>
   ```

## What the operator must do, in order

1. Provide `<HANDOVER_DIR>` (the hand-over package at commit d795d501) and `<KEY_FILE>`. Neither goes into the repository.
2. Choose `<MODEL>`, `<RPM>` and `<PARALLELISM>`. Each task runs its own model client, so the account-wide request rate
   is about `<RPM>` times the number of tasks running at once.
3. Run step 2 (stage), then step 3 (build and digest), then step 4 (secret and access), then step 5 (deploy).
4. Run step 6 (execute) and step 7 (fetch). Report the six `meta.json` lines and the `episode.json` status of each cell.
5. Run step 8 when the pilot is finished.

## Not verified in this repository

- The image has not been built and no job has run. The Dockerfile follows the hand-over image, but the base image digest,
  the `ugrp-cpu` interpreter path and the `cr_task` helper come from the base image and have not been checked here.
- `gcloud run jobs deploy` and `execute` flags were checked against the local gcloud help only. The job has no per-task
  environment override, so the cell comes from the task index.
- The physical episode was run locally only up to the approach probe (see the report). The grasp actor, which the full
  episode needs, is not in this copy, so no physical round has been completed here.
- The archive layout and the helper calls `make_tar(archive, work, names)` and `gcs_upload(bucket, name, path,
  content_type)` come from the base image's `cr_task`, which is not in this repository. Step 7 checks the archive
  layout; the calls themselves are unchecked.
