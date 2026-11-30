"""Stage the build context for the rooms3-llm image into a new folder.

The context holds the hand-over package (from a path the operator supplies; it is not part of this repository), this
repository's rooms3 code and exec-repo, the worker, the Dockerfile and the Cloud Build config. The folder also gets
layer.json: the sha256 of every staged file, so the operator can check what was built. Test folders are left out, and so
are files whose names look like keys or environment files (their names are counted, never printed).

    python3 phase3_mujoco/cloudrun/stage.py --handover <HANDOVER_DIR> --out <STAGE_DIR>

--out must not exist yet.
"""
import argparse
import hashlib
import json
from pathlib import Path
import re
import shutil
import sys

HERE = Path(__file__).resolve().parent
PHASE3 = HERE.parent
SKIP_DIRS = frozenset({"__pycache__", "tests", ".pytest_cache"})
SECRET_LIKE = re.compile(r"(^\.env|\.key$|\.pem$|\.p12$|\.pfx$|^secrets?[._-]|credential|api[_-]?key|\.token$|_token\.(txt|json)$)",
                         re.IGNORECASE)
TOP_FILES = ("worker.py", "Dockerfile", "cloudbuild.yaml")


def sha256(path):
    h = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            h.update(block)
    return h.hexdigest()


def copy_tree(source, target, counts):
    """Copy the regular files under source, skipping test folders, symbolic links and secret-like names."""
    for path in sorted(source.rglob("*")):
        if path.is_symlink() or not path.is_file():
            continue
        relative = path.relative_to(source)
        if SKIP_DIRS & set(relative.parts):
            continue
        if SECRET_LIKE.search(path.name):
            counts["secret_like_names_left_out"] += 1
            continue
        destination = target / relative
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(path, destination)
        counts["files"] += 1


def stage(handover, out, *, phase3=PHASE3, cloudrun=HERE):
    handover, out = Path(handover).resolve(), Path(out).resolve()
    if not (handover / "handover" / "layout.py").is_file():
        raise ValueError("--handover must be the root of a hand-over package (it holds handover/layout.py)")
    if out.exists():
        raise FileExistsError(f"{out} already exists; choose a new folder")
    out.mkdir(parents=True)
    counts = {"files": 0, "secret_like_names_left_out": 0}
    copy_tree(handover / "handover", out / "handover" / "handover", counts)   # run_trial.py finds its base as handover/
    copy_tree(phase3 / "rooms3", out / "phase3_mujoco" / "rooms3", counts)
    copy_tree(phase3 / "exec-repo", out / "phase3_mujoco" / "exec-repo", counts)
    for name in TOP_FILES:
        shutil.copyfile(cloudrun / name, out / name)
    staged = {path.relative_to(out).as_posix(): sha256(path) for path in sorted(out.rglob("*")) if path.is_file()}
    layer = {"schema": "rooms3.cloud-context.v1", "counts": counts, "files": staged}
    (out / "layer.json").write_text(json.dumps(layer, indent=2, sort_keys=True) + "\n")
    return layer


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--handover", required=True, type=Path, help="root of the hand-over package")
    parser.add_argument("--out", required=True, type=Path, help="a new folder for the build context")
    args = parser.parse_args(argv)
    layer = stage(args.handover, args.out)
    print(f"staged {layer['counts']['files']} files into {args.out.resolve()}; "
          f"{layer['counts']['secret_like_names_left_out']} secret-like names left out")
    return 0


if __name__ == "__main__":
    sys.exit(main())
