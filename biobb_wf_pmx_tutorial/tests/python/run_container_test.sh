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
WORKDIR="$(sed -nE 's/^[[:space:]]*working_dir_path:[[:space:]]*//p' "$CONFIG" | head -n1)"
if [ -z "${FULL_STEPS:-}" ] && grep -qE '^[[:space:]]*nsteps:' "$CONFIG"; then
  # The FEP mdp (the one containing free_energy) keeps nsteps at 50: GROMACS
  # samples dhdl every nstdhdl steps (default 50), so a shorter run writes zero
  # dhdl data points and the final `pmx analyse` fails with "No valid dgdl file
  # found." 50 matches the python-flavour CI reduction. The other MD steps go
  # to 10.
  awk '
    NR == FNR { if ($0 ~ /free_energy:/) fe[FNR] = 1; next }
    {
      if ($0 ~ /^[[:space:]]*nsteps:[[:space:]]*[0-9]+/) {
        v = 10
        for (i = 1; i <= 6; i++) if ((FNR + i) in fe) { v = 50; break }
        sub(/[0-9]+$/, v)
      }
      print
    }
  ' "$CONFIG" "$CONFIG" > "$CONFIG.new" && mv "$CONFIG.new" "$CONFIG"
  echo "==> nsteps shortened (FEP kept at 50 for dhdl sampling; set FULL_STEPS=1 for full lengths)"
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

# the venv's Python is the one on PATH (in CI: tests/python/CONTAINER_PYTHON when that
# file exists, else the runner's python3); the step tests build the pmx data path
# from the running Python's version
PYBIN="$(command -v python3)"
echo "==> venv at $VENV ($("$PYBIN" -V 2>&1))"
"$PYBIN" -m venv "$VENV"
"$VENV/bin/pip" install --quiet --upgrade pip

REQS="$SCRATCH/requirements.txt"
# python/requirements.txt is the single pip source (exactly what users install for
# the container mode) + the test-only deps
cp "$REQ_FILE" "$REQS"
echo "pytest" >> "$REQS"
echo "imagehash" >> "$REQS"
echo "==> pip installing:"; sed 's/^/    /' "$REQS"
# pmx-biobb ships no wheel, so pip compiles its C extension. GCC >= 15 (e.g.
# Ubuntu 26.04) defaults to C23, where 'bool' is a keyword and pmx.h's
# 'typedef ... bool' fails ("'bool' cannot be defined via 'typedef'"). Compile it
# as C17; harmless with older compilers. Real fix belongs in pmx-biobb.
export CFLAGS="${CFLAGS:-} -std=gnu17"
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

# --- ensure a host /data exists ------------------------------------------------
# biobb_curves / biobb_canal chdir the host to container_working_dir (/data, the
# container mount point) before launching. The real files live in biobb's sandbox
# (tests/python/sandbox_<uuid>), mounted at /data only *inside* the container, so
# the host has no /data and that chdir fails. Create an empty host /data so the
# chdir succeeds; the container uses its own /data (the sandbox mount) for the work.
if [ ! -d /data ]; then
  sudo mkdir -p /data 2>/dev/null || mkdir -p /data 2>/dev/null || true
  echo "==> host /data created (stub for the container chdir)"
fi

# --- pmx force-field data (host side) -------------------------------------------
# The step tests build gmx_lib (the gmx steps' GMXLIB) from
# $CONDA_PREFIX/lib/python<version>/site-packages/pmx/data/mutff/ (the running
# Python's version) and read it on the HOST: the native pmx_mutate / pmx_gentop use
# it directly, and conftest.py copies the FF dir it contains into the sandbox (the
# container CWD) for the containerised gromacs steps. Point CONDA_PREFIX at the venv
# itself — the biobb_pmx -> pmx-biobb dependency installs the pmx package (and its
# data) into the venv site-packages. biobb itself never reads CONDA_PREFIX, so this
# is safe.
PYVER="$("$VENV/bin/python" -c 'import sys; print("%d.%d" % sys.version_info[:2])')"
PMX_DATA="$VENV/lib/python$PYVER/site-packages/pmx/data/mutff"
if [ ! -d "$PMX_DATA" ]; then
  echo "ERROR: $PMX_DATA not found — biobb_pmx -> pmx-biobb must be installed in the venv." >&2
  exit 1
fi
export CONDA_PREFIX="$VENV"

# --- run the step-by-step test (CWD = tests/python: file: inputs + work dir) --
cd "$SCRIPT_DIR"
# Host-mode tools that shell out to a pip-installed console_script (e.g.
# extract_molecule -> check_structure from biobb_structure_checking) need the venv
# bin dir on PATH: run_biobb() spawns a shell that inherits this environment, and
# invoking "$VENV/bin/python" directly does not add "$VENV/bin" to PATH.
export PATH="$VENV/bin:$PATH"
echo "==> pytest $TEST_FILE --config $CONFIG --remove"
"$VENV/bin/python" -m pytest "$TEST_FILE" --config "$CONFIG" --remove
