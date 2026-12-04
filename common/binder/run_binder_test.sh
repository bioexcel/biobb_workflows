#!/usr/bin/env bash
#
# Binder check: build a tutorial repo the way mybinder.org does and run its notebook in it.
#
# mybinder.org runs repo2docker on the jupyter repo of the tutorial (binder/environment.yml
# is the env people get from the "launch binder" badge) and starts a JupyterLab in the
# image with 2 GB of memory. This script does the same on a runner:
#   1. clone the jupyter repo (a fresh clone of GitHub's main, as Binder builds from GitHub;
#      --ref for another branch/tag/commit),
#   2. jupyter-repo2docker --no-run in mybinder.org's own builder image (the same builder; a failed conda solve fails here,
#      e.g. on 2026-12-04 repo2docker's default python=3.10 against biobb 5.4: python>=3.11),
#   3. docker run --memory 2g: execute the notebook in the image as the user jovyan.
#
# Settings come from the workflow's jupyter test (tests/jupyter/run_test.sh, one source of
# truth): the notebook path (NOTEBOOK), the files that must exist at the end
# (EXPECTED_OUTPUTS) and the short-run edits of the notebook copy (adjust_runtime).
# The notebook in the jupyter repo is never changed.
#
# Differences from mybinder.org (cannot be reproduced here): the service's own build cache,
# queue and timeouts, its CPU and network limits, no browser (widgets are not displayed).
# The real service is probed separately by common/binder/probe_mybinder.py.
#
# Usage: common/binder/run_binder_test.sh <biobb_wf_folder> [--ref REF] [--keep] [--build-only]
#          [--run-anyway]
#   --build-only  stop after the image is built (no notebook run)
#   --run-anyway  run the notebook even if the wf has tests/jupyter/BINDER_BUILD_ONLY
# A wf whose notebook cannot finish on Binder (e.g. MD steps need more than 2 GB: out of
# our hands) has tests/jupyter/BINDER_BUILD_ONLY (first line = reason): its image is still
# built, so a broken env is still caught, but the notebook is not run.
#   env BINDER_MEMORY   memory limit of the run (default 2g, as on mybinder.org)
#   env NB_REPO_URL     a fork of the jupyter repo
#   env NB_ARTIFACT_DIR where a failed run leaves the executed notebook and the build log
# Needs docker (the builder runs as a container) and ~10 GB of free disk.
#   env BINDER_BUILDER  repo2docker image (default: the one mybinder.org runs now)
set -euo pipefail

WF="${1:?usage: $0 <biobb_wf_folder> [--ref REF] [--keep] [--build-only]}"; shift
REF=""; KEEP=0; BUILD_ONLY=0; RUN_ANYWAY=0
while [[ $# -gt 0 ]]; do
  case "$1" in
    --ref) REF="$2"; shift 2 ;;
    --keep) KEEP=1; shift ;;
    --build-only) BUILD_ONLY=1; shift ;;
    --run-anyway) RUN_ANYWAY=1; shift ;;
    *) echo "Unknown option: $1" >&2; exit 2 ;;
  esac
done
MEMORY="${BINDER_MEMORY:-2g}"

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
WF_DIR="$REPO_ROOT/$WF"
BUILD_ONLY_FILE="$WF_DIR/tests/jupyter/BINDER_BUILD_ONLY"
# shellcheck source=../notebooks/lib.sh
. "$REPO_ROOT/common/notebooks/lib.sh"
load_jupyter_settings "$WF_DIR"
[[ -n "${NB_REPO_URL:-}" ]] || { echo "ERROR: no NB_REPO_URL for $WF" >&2; exit 1; }

WORK="$REPO_ROOT/_binder_work/$WF"
IMAGE="biobb-binder-$(echo "$WF" | tr '[:upper:]_' '[:lower:]-'):check"
CONTAINER="biobb-binder-${WF}-$$"

cleanup() {
  local rc=$?
  if [[ "$rc" -ne 0 && -n "${NB_ARTIFACT_DIR:-}" ]]; then
    mkdir -p "$NB_ARTIFACT_DIR"
    [[ -s "$WORK/executed.ipynb" ]] && cp "$WORK/executed.ipynb" "$NB_ARTIFACT_DIR/${WF}_binder_executed.ipynb"
    [[ -s "$WORK/build.log" ]] && cp "$WORK/build.log" "$NB_ARTIFACT_DIR/${WF}_binder_build.log"
  fi
  docker rm -f "$CONTAINER" >/dev/null 2>&1 || true
  docker rmi -f "$IMAGE" >/dev/null 2>&1 || true
  if [[ "$KEEP" -ne 1 ]]; then rm -rf "$WORK" 2>/dev/null || true; else echo "Kept: $WORK"; fi
  exit "$rc"
}
trap cleanup EXIT

echo ">>> [1/4] clone $NB_REPO_URL ${REF:+(ref $REF)}"
rm -rf "$WORK"; mkdir -p "$WORK"
if [[ -n "$REF" ]]; then
  git clone --quiet "$NB_REPO_URL" "$WORK/repo"
  git -C "$WORK/repo" checkout --quiet "$REF"
else
  git clone --quiet --depth 1 "$NB_REPO_URL" "$WORK/repo"
fi
echo "  commit $(git -C "$WORK/repo" rev-parse --short HEAD)"
[[ -f "$WORK/repo/binder/environment.yml" ]] || { echo "FAIL: the repo has no binder/environment.yml"; exit 1; }
[[ -f "$WORK/repo/$NOTEBOOK" ]] || { echo "ERROR: notebook not found: $NOTEBOOK" >&2; exit 1; }
if grep -qE '^ *- *python([=<>! ]|$)' "$WORK/repo/binder/environment.yml"; then
  echo "  python: $(grep -E '^ *- *python' "$WORK/repo/binder/environment.yml" | head -1 | sed -E 's/^ *- *//')"
else
  echo "  python: none named in binder/environment.yml (repo2docker will pin its default)"
fi

echo ">>> [2/4] repo2docker build (as mybinder.org)"
# The SAME builder image mybinder.org runs (https://mybinder.org/versions), not the PyPI
# release: on 2026-12-04 the release (2026.4.0, micromamba 2.3.3) built dna_helparms,
# pmx_tutorial and structure_checking, while mybinder.org's dev build (sharded repodata)
# failed all three. Fallback: the builder's `main` tag. BINDER_BUILDER overrides.
if [[ -z "${BINDER_BUILDER:-}" ]]; then
  BINDER_BUILDER="$(curl -fsS -m 30 https://mybinder.org/versions 2>/dev/null \
    | python3 -c 'import json,sys; print(json.load(sys.stdin)["builder"])' 2>/dev/null || true)"
  if [[ -z "$BINDER_BUILDER" ]]; then
    BINDER_BUILDER="quay.io/jupyterhub/repo2docker:main"
    echo "::warning::cannot read mybinder.org/versions: using $BINDER_BUILDER"
  fi
fi
echo "  builder: $BINDER_BUILDER"
for attempt in 1 2 3; do docker pull -q "$BINDER_BUILDER" >/dev/null && break; sleep 20; done
set +e
# mybinder.org's user; without these repo2docker builds for the caller (on CI: runner,
# uid 1001, repo in /home/runner), which is not the image users get (first run, 2026-12-04).
# The builder runs in a container and builds through the host's docker daemon.
docker run --rm -v /var/run/docker.sock:/var/run/docker.sock -v "$WORK/repo:/src:ro" \
  "$BINDER_BUILDER" jupyter-repo2docker --no-run --user-name jovyan --user-id 1000 \
  --image-name "$IMAGE" /src 2>&1 | tee "$WORK/build.log"
BUILD_RC=${PIPESTATUS[0]}
set -e
if [[ "$BUILD_RC" -ne 0 ]]; then
  echo "FAIL: the Binder image does not build (repo2docker exit code $BUILD_RC)"
  echo "--- the solver's message ---"
  grep -E "error +libmamba|are incompatible|is not installable|nothing provides|Could not solve|critical" "$WORK/build.log" | head -20 || true
  exit 1
fi
echo "  image built: $(docker image inspect "$IMAGE" --format '{{.Size}}' | awk '{printf "%.1f GB", $1/1e9}')"
if [[ "$BUILD_ONLY" -eq 1 ]]; then echo "PASS: $WF builds on Binder"; exit 0; fi
if [[ -f "$BUILD_ONLY_FILE" && "$RUN_ANYWAY" -eq 0 ]]; then
  echo "::notice::$WF: Binder build only, the notebook is not run: $(head -1 "$BUILD_ONLY_FILE")"
  echo "PASS: $WF builds on Binder (notebook not run: tests/jupyter/BINDER_BUILD_ONLY)"
  exit 0
fi

echo ">>> [3/4] run the notebook in the image (memory limit $MEMORY, user jovyan)"
mkdir -p "$WORK/in"
cp "$WORK/repo/$NOTEBOOK" "$WORK/in/notebook.ipynb"
adjust_runtime "$WORK/in/notebook.ipynb"
NB_DIR="$(dirname "$NOTEBOOK")"
set +e
docker run --name "$CONTAINER" --memory "$MEMORY" --memory-swap "$MEMORY" \
  -v "$WORK/in:/in:ro" "$IMAGE" bash -c '
    cd "/home/jovyan/'"$NB_DIR"'" || exit 1
    cp /in/notebook.ipynb ./_binder_check.ipynb || exit 1
    jupyter nbconvert --to notebook --execute --allow-errors \
      --ExecutePreprocessor.timeout=10800 --output _binder_check_executed.ipynb _binder_check.ipynb
    rc=$?
    # how close to the limit it came, and whether the limit killed anything (cgroup v2),
    # printed even when the run failed: the OOM killer often kills only the kernel, and
    # nbconvert then reports "Kernel died" with an ordinary exit code
    p=$(cat /sys/fs/cgroup/memory.peak 2>/dev/null)
    k=$(grep "^oom_kill " /sys/fs/cgroup/memory.events 2>/dev/null | cut -d" " -f2)
    [ -n "$p" ] && echo "  peak memory of the run: $((p / 1048576)) MiB of '"$MEMORY"'"
    [ "${k:-0}" -gt 0 ] && echo "  OUT OF MEMORY: $k process(es) killed at the limit"
    exit $rc' 2>&1 | tee "$WORK/run.log"
RC=${PIPESTATUS[0]}
set -e

echo ">>> [4/4] check the result"
if [[ "$RC" -eq 137 ]] || grep -q "OUT OF MEMORY:" "$WORK/run.log"; then
  echo "FAIL: out of memory at the $MEMORY limit of mybinder.org (exit code $RC)."
  echo "      Not fixable in the env: if the notebook cannot use less, add"
  echo "      $WF/tests/jupyter/BINDER_BUILD_ONLY (first line = reason)."
  exit 1
elif [[ "$RC" -ne 0 ]]; then
  echo "FAIL: the notebook run did not finish (exit code $RC)"
  exit 1
fi
mkdir -p "$WORK/files"
docker cp "$CONTAINER:/home/jovyan/$NB_DIR/_binder_check_executed.ipynb" "$WORK/executed.ipynb"
docker cp "$CONTAINER:/home/jovyan/." "$WORK/files" >/dev/null 2>&1 || true
FAIL=0
report_executed "$WORK/executed.ipynb" || FAIL=1
check_outputs "$WORK/files" || FAIL=1
if [[ "$FAIL" -eq 0 ]]; then
  echo "PASS: $WF works on Binder"
else
  echo "FAIL: $WF does not work on Binder"
  exit 1
fi
