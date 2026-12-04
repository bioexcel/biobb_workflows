# biobb_wf_md_setup — tests

End-to-end tests per flavour. `python/` is the step-by-step pytest suite
(already run in CI). `docker/`, `cwl/`, `airflow/`, `jupyter/` and `nextflow/` are local
e2e scripts (can also be triggered manually from GitHub Actions, see
`docs/testing.md`).

The workflow is the full 25-step GROMACS MD protocol on 1AKI (lysozyme):
pdb2gmx → solvate → genion → minimization → NVT → NPT → free MD → rmsd/rgyr →
trajectory imaging, final output `gppmdsim.tpr` (step24 grompp).

**Runtime reduction:** every e2e script reduces all `mdp nsteps` to `10` in
the local copy it runs (the `adjust_runtime` hook) — the same reduction the
CI python flavour applies in `python-reusable.yaml` — so the 4 mdrun steps
take seconds instead of days. The committed `workflow.yml` / CWL input /
airflow inputs / notebook are never modified.

Expect on the first run (containers are pulled/cached afterwards):

- `docker` & `jupyter`: image build (~20 min, same image — the jupyter test
  reuses the tag the docker test built).
- `cwl` / `airflow`: one `quay.io/biocontainers/*` image per tool step
  (~20 images), pulled through the host docker daemon.
- `jupyter`: the notebook also fetches the 1AKI PDB from RCSB at run time.

## Running (one by one)

```console
cd biobb_workflows/biobb_wf_md_setup/tests

./docker/run_test.sh        # 1. docker flavour
./cwl/run_test.sh           # 2. cwl flavour
./airflow/run_test.sh       # 3. airflow flavour
./jupyter/run_test.sh       # 4. jupyter flavour
./nextflow/run_test.sh      # 5. nextflow flavour
```

or all five in sequence:

```console
./run_all.sh
```

Useful options (same for all five):

- `--keep` — keep the image / scratch folders after the run, to inspect what happened
- docker & jupyter: `--pull` runs the **published** image from GitHub Container
  Registry instead of building it; `--no-build` skips the build (image must exist
  already)
- cwl only: `EXTRA_CWL_ARGS="--no-match-user" ./run_test.sh` (needed on Mac ARM)
- airflow only: `TIMEOUT_MIN=120 ./run_test.sh` sets the max waiting time
- jupyter only: `NB_REPO_URL=<url> ./run_test.sh` overrides the notebook repo
  (e.g. to test a fork/branch)
- nextflow only: `PROFILE=apptainer ./run_test.sh` uses the apptainer profile, `FULL_STEPS=1`
  skips the runtime cuts, `EXTRA_NF_ARGS="..."` adds `nextflow run` arguments (the script is
  generated with the workflow by utils_biobb `nextflow_wf_generator.py`)

Each script prints `PASS:`/`FAIL:` lines and a final `PASS`/`FAIL` summary, and exits
with a non-zero code on failure (so scripts/CI can detect it).

## Python container flavours (docker / singularity)

In addition to the standard conda-based `python/workflow.yml`, this workflow ships
`python/workflow.docker.yml` and `python/workflow.singularity.yml`: the same steps, but
the biobb python code runs **pip-installed (no conda)** and every step's binaries
(`gmx`, `reduce`, ...) run inside a docker / singularity container. The step-by-step
pytest wrappers are `python/biobb_wf_md_setup_{docker,singularity}.py`; they reuse the
standard step functions verbatim and differ only in the `--config`.

Run them with the dedicated script (pip-installs the biobb packages from
`python/requirements.txt` and shortens `nsteps → 10`; with singularity, biobb pulls each
image once and reuses it, so the ~22 gromacs steps download one image, not 22):

```console
cd biobb_workflows/biobb_wf_md_setup/tests/python

./run_container_test.sh docker        # needs a running docker daemon
./run_container_test.sh singularity   # linux only
```

Env: `FULL_STEPS=1` (skip the nsteps reduction), `KEEP=1` (keep venv/scratch/work dir),
`VENV_DIR=<dir>` (reuse a venv). In CI these run in `python-container-tests.yaml` (one
docker + one singularity job), triggered by changes to this workflow's `python/` or
`tests/python/`.

## Known risk

`step21` (gmx_rgyr) is commented out in the pytest suite, so the e2e flavours
are the first to run it end-to-end; with a 10-step trajectory the rmsd/rgyr
xvg files contain a single point — if a step fails there, suspect the short
trajectory first.
