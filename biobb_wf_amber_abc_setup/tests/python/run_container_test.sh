#!/usr/bin/env bash
#
# Run the DOCKER or SINGULARITY flavour of a python workflow's step-by-step test
# WITHOUT conda. The biobb python packages are pip-installed (from the workflow's
# python/requirements.txt) and every step's executables run inside a docker or singularity
# container, as declared by the container_image / container_path properties in
# workflow.<variant>.yml.
#
# The script is workflow-agnostic: it derives the workflow dir from its own
# location (<wf>/tests/python/run_container_test.sh) unless one is given as $2.
#
# Usage:
#   run_container_test.sh <docker|singularity> [workflow_name]
#
#     <docker|singularity>  flavour -> selects workflow.<variant>.yml + runtime
#     [workflow_name]       biobb workflow dir (default: this script's workflow)
#
# Environment:
#   VENV_DIR      reuse an existing venv instead of a throwaway one
#   FULL_STEPS=1  do NOT shorten nsteps (run the full-length MD steps)
#   KEEP=1        keep the venv / scratch config / working dirs after the run
#   BIOBB_SINGULARITY_DIR  keep the singularity images biobb pulls in this folder,
#                 to reuse them in later runs (default: the throwaway scratch dir)
#
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
WF_DIR="$(dirname "$(dirname "$SCRIPT_DIR")")"          # .../biobb_wf_<name>

VARIANT="${1:-}"
WF_NAME="${2:-$(basename "$WF_DIR")}"

case "$VARIANT" in
  docker | singularity) ;;
  *)
    echo "usage: $0 <docker|singularity> [workflow_name]" >&2
    exit 2
    ;;
esac

PY_DIR="$WF_DIR/python"
CONFIG_SRC="$PY_DIR/workflow.${VARIANT}.yml"
REQ_FILE="$PY_DIR/requirements.txt"
TEST_FILE="${WF_NAME}_${VARIANT}.py"

for f in "$CONFIG_SRC" "$REQ_FILE" "$SCRIPT_DIR/$TEST_FILE"; do
  [ -f "$f" ] || { echo "ERROR: missing $f" >&2; exit 1; }
done

# --- scratch config: shorten nsteps for a fast end-to-end MD pipeline test -----
SCRATCH="$(mktemp -d "${TMPDIR:-/tmp}/biobb_container_cfg.XXXXXX")"
CONFIG="$SCRATCH/workflow.${VARIANT}.yml"
cp "$CONFIG_SRC" "$CONFIG"

adjust_runtime() {
  # The test environment resolves ambertools to a nompi build. Run the short
  # sander minimization serially by stripping MPI settings from the scratch config.
  local SED_INPLACE
  if sed --version >/dev/null 2>&1; then SED_INPLACE=(sed -i); else SED_INPLACE=(sed -i ''); fi
  "${SED_INPLACE[@]}" "/binary_path: sander.MPI/d" "$1"
  "${SED_INPLACE[@]}" "/^[[:space:]]*mpi_np: [0-9]*$/d" "$1"
  "${SED_INPLACE[@]}" "/^[[:space:]]*mpi_bin: mpirun$/d" "$1"
}
adjust_runtime "$CONFIG"

WORKDIR="$(sed -nE 's/^[[:space:]]*working_dir_path:[[:space:]]*//p' "$CONFIG" | head -n1)"
if [ -z "${FULL_STEPS:-}" ] && grep -qE '^[[:space:]]*nsteps:' "$CONFIG"; then
  sed -i.bak -E 's/^([[:space:]]*nsteps:[[:space:]]*)[0-9]+/\110/' "$CONFIG"
  rm -f "$CONFIG.bak"
  echo "==> nsteps shortened to 10 (set FULL_STEPS=1 to run full lengths)"
fi

# AMBER MD/min steps declare their length via mdin nstlim (MD) / maxcyc
# (minimization), not nsteps. Cap those in the scratch config too, so a fast run
# still emits a short-but-valid trajectory/log for the downstream process_* and
# cpptraj_* steps (ntpr/ntwx are 50, so ~10 entries/frames remain). FULL_STEPS=1
# skips this and the nsteps cap to run the full-length MD.
if [ -z "${FULL_STEPS:-}" ] && grep -qE '^[[:space:]]*(nstlim|maxcyc):' "$CONFIG"; then
  sed -i.bak -E 's/^([[:space:]]*nstlim:[[:space:]]*)[0-9]+/\1500/' "$CONFIG"
  sed -i.bak -E 's/^([[:space:]]*maxcyc:[[:space:]]*)[0-9]+/\1500/' "$CONFIG"
  rm -f "$CONFIG.bak"
  echo "==> nstlim/maxcyc capped to 500 (set FULL_STEPS=1 to run full lengths)"
fi

# --- docker: run the container as the invoking (host) user --------------------
# biobb's docker run has no --user by default, so the container runs as the image
# user and owns the output files it writes into the sandbox. biobb then
# post-processes those files on the host (e.g. acpype's gro/itp/top via fileinput),
# which fails with a PermissionError because the host user can't modify files it
# doesn't own. Injecting container_user_id into global_properties (biobb merges it
# into every step) makes it add `--user <uid>:<gid>`, so the container runs as the
# host user — the same default singularity already uses.
if [ "$VARIANT" = "docker" ]; then
  _UGID="$(id -u):$(id -g)"
  awk -v ins="  container_user_id: \"${_UGID}\"" \
    '{ print } /^global_properties:/ && !done { print ins; done = 1 }' \
    "$CONFIG" > "$CONFIG.tmp" && mv "$CONFIG.tmp" "$CONFIG"
  echo "==> docker: injecting container_user_id ${_UGID} (run container as host user)"
fi

# --- venv + pip install the biobb packages from python/requirements.txt -------
if [ -n "${VENV_DIR:-}" ]; then
  VENV="$VENV_DIR"; VENV_OWNED=0
else
  VENV="$(mktemp -d "${TMPDIR:-/tmp}/biobb_container_venv.XXXXXX")"; VENV_OWNED=1
fi

cleanup() {
  rc=$?
  # what biobb pulled: one .sif per unique container_image
  if [ "$VARIANT" = "singularity" ] && [ -d "${BIOBB_SINGULARITY_DIR:-}" ]; then
    echo "==> singularity images in $BIOBB_SINGULARITY_DIR:"
    ls -1sh "$BIOBB_SINGULARITY_DIR" | sed 's/^/    /'
  fi
  # best-effort removal of the workflow work dir (a failed step skips --remove)
  if [ -z "${KEEP:-}" ] && [ -n "${WORKDIR:-}" ]; then
    rm -rf "$SCRIPT_DIR/$WORKDIR"
  fi
  if [ "$VENV_OWNED" = "1" ] && [ -z "${KEEP:-}" ]; then
    rm -rf "$VENV"
  fi
  rm -rf "$SCRATCH"
  return $rc
}
trap cleanup EXIT

echo "==> venv at $VENV"
python3 -m venv "$VENV"
"$VENV/bin/pip" install --quiet --upgrade pip

REQS="$SCRATCH/requirements.txt"
# python/requirements.txt is the single pip source (exactly what users install for
# the container mode) + the test-only deps
cp "$REQ_FILE" "$REQS"
echo "pytest" >> "$REQS"
echo "imagehash" >> "$REQS"
echo "==> pip installing:"; sed 's/^/    /' "$REQS"
"$VENV/bin/pip" install -r "$REQS"
# fail fast if any pip-installed biobb package is missing (import name == pip name)
"$VENV/bin/python" -c "import importlib; [importlib.import_module(l.split('==')[0].strip()) for l in open('$REQS') if l.startswith('biobb_')]; print('==> biobb import OK')"

# --- container runtime --------------------------------------------------------
if [ "$VARIANT" = "docker" ]; then
  command -v docker >/dev/null 2>&1 || { echo "ERROR: 'docker' not on PATH." >&2; exit 1; }
  if ! docker info >/dev/null 2>&1; then
    echo "ERROR: docker daemon not running (start Docker Desktop / 'sudo service docker start')." >&2
    exit 1
  fi
  echo "==> docker daemon OK (images pulled lazily, cached by docker)"
else
  if ! command -v singularity >/dev/null 2>&1; then
    echo "==> singularity not found, attempting install (needs sudo)..."
    if command -v apt-get >/dev/null 2>&1; then
      sudo apt-get update -y && sudo apt-get install -y singularity-container
    else
      echo "ERROR: cannot auto-install singularity on this platform." >&2; exit 1
    fi
  fi
  command -v singularity >/dev/null 2>&1 || { echo "ERROR: 'singularity' not available." >&2; exit 1; }
  echo "==> singularity: $(singularity --version 2>&1 | head -n1)"
  # biobb (biobb_common >= 5.4.0) pulls each image the first time a step uses it,
  # into $BIOBB_SINGULARITY_DIR (default ~/.biobb/singularity), and reuses it for
  # the later steps. Keep the images and singularity's own download cache in the
  # scratch dir (removed at the end), unless the caller set these to folders to reuse.
  export BIOBB_SINGULARITY_DIR="${BIOBB_SINGULARITY_DIR:-$SCRATCH/sif}"
  export SINGULARITY_CACHEDIR="${SINGULARITY_CACHEDIR:-$SCRATCH/singularity_cache}"
  mkdir -p "$SINGULARITY_CACHEDIR"
  echo "==> singularity images: pulled by biobb into $BIOBB_SINGULARITY_DIR"
fi

# --- ensure a host /data exists + stage the mdin files for the host-side read ---
# Two host-side /data needs:
#   1) Some biobb tools chdir the host to container_working_dir (/data, the
#      container mount point) before launching. The real files live in biobb's
#      sandbox (tests/python/sandbox_<uuid>), mounted at /data only *inside* the
#      container, so the host has no /data and that chdir fails.
#   2) sander_mdrun reads its input mdin on the HOST from the container volume
#      path. biobb stages each input mdin to /data/<basename> inside the
#      container, and create_mdin() opens exactly that path *on the host*. The
#      sandbox is mounted at /data only inside the container, so that host read
#      raises FileNotFoundError unless the mdin also exists in a host /data.
# Create a host /data (for the chdir) and copy the mdin files into it (for the
# sander host-side read). The container keeps using its own /data (sandbox mount).
if [ ! -d /data ]; then
  sudo mkdir -p /data 2>/dev/null || mkdir -p /data 2>/dev/null || true
  echo "==> host /data created (stub for the container chdir + host-side mdin read)"
fi
if [ -d "$SCRIPT_DIR/ABCix_config_files" ] && ls "$SCRIPT_DIR"/ABCix_config_files/*.in >/dev/null 2>&1; then
  cp -f "$SCRIPT_DIR"/ABCix_config_files/*.in /data/ 2>/dev/null \
    || sudo cp -f "$SCRIPT_DIR"/ABCix_config_files/*.in /data/ 2>/dev/null \
    || echo "WARN: could not stage mdin files into host /data (sander steps will fail)"
  echo "==> staged mdin files into host /data (sander_mdrun host-side mdin read)"
fi

# --- run the step-by-step test (CWD = tests/python: file: inputs + work dir) --
cd "$SCRIPT_DIR"
# Host-mode tools that shell out to a pip-installed console script need the venv
# bin dir on PATH: run_biobb() spawns a shell that inherits this environment, and
# invoking "$VENV/bin/python" directly does not add "$VENV/bin" to PATH.
export PATH="$VENV/bin:$PATH"
echo "==> pytest $TEST_FILE --config $CONFIG --remove"
"$VENV/bin/python" -m pytest "$TEST_FILE" --config "$CONFIG" --remove
