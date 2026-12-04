---
name: biobb-release
description: Update every BioBB workflow and flavour of biobb_workflows to a new set of biobb package versions (a BioBB release), test it, publish the images and the registry entries. Use when the user says a new BioBB release is out, asks to bump/update the biobb versions of the workflows, or runs /biobb-release.
---

# BioBB release: new biobb versions in every workflow and flavour

You drive the release; the scripts do the edits. Never hand-edit version strings: run
the scripts so every file is changed the same way. Stop and ask the user at the three
**GATES**; never push, merge or publish without an explicit yes at that gate.

Tools (all in this repo):
- `common/release/bump_versions.py` (scan / latest / check / apply): pins, image tags,
  conda lines, `docker/VERSION`, jupyter env files. Read its docstring once.
- `common/python/check_versions.py --strict-flavours`: every flavour of every workflow
  pins the same versions.
- `common/galaxy/galaxy_wf.py` (check / update / run): the Galaxy `.ga` workflows against
  https://biobb.usegalaxy.es.
- `common/drift/list_envs.py`, `common/drift/solve.py`: dry-run solves (nothing installed).
- Background: `docs/ci.md` §1.1-1.2 (update flow, publish chain), `docs/testing.md`
  §1.5b (past breakages and their fixes), `AGENTS.md`.

Keep a scratch folder for the release files (use the session scratchpad); below it is
`$REL`. The release label (e.g. `2026.2`) is `$LABEL`.

## Batches: some workflows now, the rest later (optional)

The user may release a few workflows first (the easy ones) and the others in later
batches. Ask at preflight. For a batch, `$WFS` is its comma list (`md_setup,godmd`), and
steps 0-6 run once per batch with these differences:

- Every `bump_versions.py` call takes `--wf $WFS`: only those folders and their jupyter
  repos are read and edited, and `--docker-version` writes only their `docker/VERSION`.
  The three amber workflows share one jupyter repo: the script refuses one without the
  other two.
- Versions (GATE 1) are chosen once for the whole release, in the first batch: `latest`
  without `--wf`. Write the release file to `common/release/$LABEL.json` (not `$REL`:
  the scratchpad does not survive until the next batch) and commit it with the first
  batch. A later batch reuses it. First run `latest --wf $WFS`: if a newer version has
  come out since (often the very reason a workflow waited), the user decides, and that
  batch updates the file.
- One branch per batch: `release/$LABEL-1`, `release/$LABEL-2`, ... Merge each one
  (GATE 3) before the next batch starts.
- `galaxy_wf.py update` / `check` and `check_versions.py --strict-flavours` take the
  batch's full folder names (`biobb_wf_md_setup ...`). The Colab and biopython edits:
  only in the batch's jupyter repos. In step 5.3 run
  `git submodule update --remote <wf>/jupyter ...` with the batch's paths only (without
  paths, every pointer moves, and other tutorials' changes would skip the daily probe's
  test). jupyter-sync stays off from the push to the merge of each batch, and is back on
  between batches.
- The step 2 solve covers every env (only the batch's changed; the rest are what the daily
  check solves anyway).
- Tests and the publish chain run only for the changed folders (docs/ci.md §1.1b), so the
  merge publishes only the batch's images as `$LABEL`. At GATE 3 check that each of them
  was published. The other images stay as they are until their batch.
- WorkflowHub: `-f tutorials=biobb_wf_x/,biobb_wf_y/` (keep the trailing `/`: entries are
  matched by substring, and `biobb_wf_md_setup` also matches `biobb_wf_md_setup_mutations`).
  bio.tools: `-f only=biobb_wf_x,biobb_wf_y`.
- Only in the LAST batch: remove the `tests/python/CONTAINER_PYTHON` files whose reason
  the release fixes (step 3.3), and a Colab line in `common/drift/known_failures.tsv`
  once all notebooks pass. (2026.2's last batch also replaced the global Python 3.12
  pin of the container tests with those files, and switched python-lint to
  `--strict-flavours`.)
- What is left: `grep -L "^$LABEL$" biobb_wf_*/docker/VERSION`.

## 0. Preflight

1. Ask the user for the release label if they did not give it, and whether all workflows
   go out now or a batch (above).
2. `git status` on `main`, up to date with origin (`git pull --ff-only`). Uncommitted
   user changes: leave them alone and never stage them; ask if they block a step.
3. The jupyter tutorial repos (`bioexcel/<repo>`; the three amber sub-workflows share
   `bioexcel/biobb_wf_amber`) are edited ONLY in their own checkouts in
   `../tutorials/<repo>` next to this repo (`$BIOBB_TUTORIALS` overrides),
   never through this repo's `<wf>/jupyter` submodules. In each:
   `git status -sb` clean and on main (ask otherwise), then `git pull --ff-only`.
4. `gh auth status` works (pushes, workflow runs).
5. Create the branch `release/$LABEL` in this repo.

## 1. Choose the versions (GATE 1)

1. `python3 common/release/bump_versions.py scan --jupyter` shows what is written today
   (flavours can be out of step: the release brings them in line).
2. `python3 common/release/bump_versions.py latest --jupyter --out $REL/release.json`
   proposes the latest bioconda version of every package.
3. Show the user the table (package, current, proposed). They may: accept, change a
   version, or remove a package (removed = untouched everywhere). If they give a list
   instead, write `$REL/release.json` from it (`{"versions": {...}, "overrides": {}}`).
4. `python3 common/release/bump_versions.py check $REL/release.json` and handle every
   line that is not `ok`:
   - **DECIDE** (a pin with an explanatory comment, e.g. "3.16.2 is the last working
     release"): read the comment, check whether the new version fixes the reason (the
     package changelog / issues), and ask the user: bump it, or keep the old pin (then
     remove that package from `release.json`, or leave that file out by asking).
   - **note: DIFFERENT kind of build**: an image changes family (e.g. a gromacs build of
     biobb_analysis replaced by the noarch one). Check the new image contains the tools
     those steps need (`docker run --rm quay.io/biocontainers/<pkg>:<tag> which gmx cpptraj`)
     or set an override.
   - **PROBLEM: no image yet**: bioconda builds the quay.io and depot images a few hours
     after the package. Wait and re-run `check`; do not work around it.
   - **PROBLEM: several builds**: add the override the message suggests, after asking.
5. GATE 1: show the final table, the decisions and the overrides. Continue only on yes.

## 2. Will it install? (before touching anything)

Apply to the files (they are in git, so this is reversible), then dry-run solve:

```bash
python3 common/release/bump_versions.py apply $REL/release.json --jupyter --docker-version $LABEL
python3 common/drift/list_envs.py $REL/solve --local-jupyter
python3 common/drift/solve.py --solver conda --exe "$(command -v conda)" --platform linux-64 \
  --work $REL/solve --out $REL/solve --jobs 3
# the Binder envs (binder/environment.yml; repo2docker adds python=3.10 when the file names
# no python, which biobb 5.4 cannot use: all 2026.2 Binder builds failed on 2026-12-04)
python3 common/drift/solve.py --solver conda --exe "$(command -v conda)" --platform linux-64 \
  --work $REL/solve --out $REL/solve --jobs 3 --binder-only
```

The script rewrites pins written `pkg==X` (and `bioconda::pkg=X`). A pin written with
one `=` in an env file (`pkg=X`) stays as it was: change it to `==` and re-run `apply`
(2026.2: structure_checking's tutorial env).

Every environment must say `ok`. A failure is a real conflict in the new release: read
the reason, compare with `docs/testing.md` §1.5b, propose a fix (usually a pin) to the
user. osx-64 / osx-arm64 solves are optional (`--platform osx-64`): failures there are
only expected when the wf has `tests/python/MACOS_SKIP` (arm64 falls back to osx-64).

## 3. The rest of the release edits

1. Galaxy: `python3 common/galaxy/galaxy_wf.py update` then `check`. "server behind"
   means the BioBB Galaxy server lacks the newer tool: list those for the user (the
   server admins at INB must update it); never downgrade the `.ga`. Missing tools: same.
   The server is often down: then `update` stops (exit 1) and `check` warns "Not checked"
   and passes, as do the CI Galaxy tests. Do not wait for it: the batch goes on without
   Galaxy, and its `docs/testing.md` row says Galaxy was not checked (§2.3).
2. Consistency: `python3 common/python/check_versions.py --strict-flavours` must pass
   (python-lint runs it in strict mode since 2026.2).
3. Release-only reminders (check the user's memory notes too):
   - the container tests (`python-container-tests.yaml`) use the runner's `python3`, unless
     a workflow names another Python in the first line of `tests/python/CONTAINER_PYTHON`
     (since 2026.2: pmx_tutorial, flexdyn and autoencoder at 3.12; each file says why).
     Remove a file when the release fixes its reason (ask);
   - Colab (docs/testing.md §2.4): the notebooks' Colab cell (in the jupyter repos)
     hard-codes `lib/python3.12/site-packages` and creates the env without a Python pin,
     while Colab runs Python 3.13 (check `latest/meta/colab.txt` on `drift-snapshots`). First
     dry-run solve the new jupyter envs with `python=<Colab's version>` added (as in
     step 2): on 2026-11-24 biobb_analysis, biobb_mem, biobb_amber, biobb_flexdyn and
     biobb_flexserv still declared `python <3.13`, and pmx pinned `scipy 1.13`. Tell the
     user which envs cannot get Colab's Python with the chosen versions. Then try the fix
     without editing anything: `gh workflow run colab-check.yaml -f try_python_fix=true`
     (env with Colab's Python + matching paths, test copy only).
     Propose a cell that READS Colab's Python when it runs instead of writing `3.13`. Then
     the next Colab move needs no notebook edits, only builds of the compiled biobb packages
     for that Python. (No Google roadmap; Colab got 3.11 in Jan 2025, 3.12 in Aug 2025 and
     3.13 in Aug 2026, about 22 months after each Python release, so 3.14 is likely about
     Aug 2027; the daily check flags the change.) The `!` lines are IPython shell commands,
     which substitute `{pyver}`:
     ```python
     pyver = "%d.%d" % sys.version_info[:2]  # Colab's Python, read when the cell runs
     !/usr/local/miniforge/condabin/mamba create -f <repo>/conda_env/environment.yml python={pyver} -y
     _ = (sys.path.append(f"/usr/local/miniforge/envs/<env>/lib/python{pyver}/site-packages/"))
     ```
     Use the same `pyver` wherever a cell builds a `lib/python3.x` path: today only pmx's
     `gmxlib`, in cells that already check `google.colab` (find them with
     `grep -rn "python3\." $BIOBB_TUTORIALS/<repo>/*/notebooks`). `try_python_fix` checks
     the same outcome on the test image (it writes the image's version into the copy);
     once a cell uses `{pyver}` it changes nothing there. Agree the cell change with the
     user before editing the jupyter repos. Once the Colab check passes with the new cell, remove
     the `colab-check.yaml` line from `common/drift/known_failures.tsv` (it hides the
     Colab failures from the weekly issue until then);
   - Colab biopython workaround (added by the user in Nov 2026 to md_setup,
     protein-complex_md_setup, ligand_parameterization and godmd): `!pip install biopython==1.86`
     after the env is created. It works only because the env (3.12) is APPENDED to the
     kernel's `sys.path`. pip puts a Python-3.13 biopython into Colab's own site-packages,
     which comes first and replaces the env's 3.12-compiled `Bio.PDB.ccealign` (the first
     error in most notebooks, docs/testing.md §2.4). Once the cell builds the env with
     Colab's Python, the line is not needed. Worse, it then shadows the env's biopython
     with a version biobb did not ask for. So: in the notebooks whose cell gets the Python
     fix, remove the line (`grep -rn "pip install biopython" $BIOBB_TUTORIALS/*/*/notebooks`).
     Keep it only for a notebook whose env still cannot get Colab's Python, and there make
     its version match the env's biopython (`conda list -n <env> biopython` in the solve).
     It does not help for other 3.12-compiled modules (MDAnalysis, mdtraj);
   - Colab manual instructions in the notebooks ("uncomment when running in google colab"):
     the Colab check runs the cells as they are, so a commented-out Colab line makes the
     notebook fail even when the env installs with Colab's Python (dna_helparms: Curves+
     writes nothing without `stdlib_path`, then 65 cells fail in a cascade). Make each one
     automatic, in the batch's jupyter repos, next to the `pyver` cell fix:
     `if 'google.colab' in sys.modules:` + the line (`sys` is imported by the Colab setup
     cell, which runs everywhere). Find them per notebook, skipping the `.web`/`.docs`
     copies: cells whose lines mention colab with "uncomment", "comment", "don't execute"
     or "ALWAYS". All done in 2026.2 (dna_helparms, flexdyn, flexserv, haddock; then
     amber ×4, cmip and structure_checking: `AMBERHOME`). Cells that must not run in
     Colab are skipped with `if 'google.colab' not in sys.modules:`. The amber `mpi_bin`
     lines ("comment in google colab") are commented out by default, so they need no
     edit. Copy the pattern for any new notebook. Re-run the Colab check after the push
     to `main` of the jupyter repo (the check reads the repo's `main`, not this branch).
   - Output folders (biobb_common 5.4.0): a tool now stops with `FileNotFoundError ...
     Unexisting <argument> directory.` when the folder of one of its output files does
     not exist (5.3.1 had that check commented out). A notebook that writes into a folder
     no cell creates then fails in the jupyter e2e test and in Colab (haddock, batch 6:
     `docking/step_outputs` was never created, so `topology` and the 15 docking cells
     after it failed; the python flavour was not affected). In the batch's notebooks,
     check that every output path's folder is created by an `os.makedirs(...,
     exist_ok=True)` before the tool runs, and add the missing ones next to the cell that
     creates the other folders;
   - `docker/VERSION` was set to `$LABEL` by `apply --docker-version`.
4. Markdown files are not edited by the script; `scan` lists those quoting versions:
   update READMEs only where a version is part of an instruction. One exception, always
   by hand: the README of each jupyter repo (in `$BIOBB_TUTORIALS/<repo>`) states the
   release under `## Version` (e.g. `2026.1 Release`): set it to `$LABEL Release` in the
   batch's repos, in the same commit as their other edits
   (`grep -A1 "^## Version" $BIOBB_TUTORIALS/<repo>/README.md`). The nextflow module
   READMEs quote the adapter's own biobb version: leave them.

## 4. Review (GATE 2)

Show the user: files changed per workflow (`git diff --stat`, and `git -C tutorials/<repo> diff
--stat` for each jupyter repo), the decisions from step 1, solve results, Galaxy report.
GATE 2: push only on yes.

## 5. Push and test

Order matters (docs/ci.md §1.2): images and the jupyter e2e read the jupyter repos'
`main` at build time.

1. Switch off the daily jupyter probe so it cannot publish images from the new jupyter
   envs under the old label while this repo is still being tested:
   `gh workflow disable jupyter-sync.yaml` (drift-daily leaves manually disabled
   workflows alone).
2. Each jupyter repo, in `tutorials/<repo>`: commit
   `Update biobb packages to the $LABEL release` and push to `main`.
3. This repo, on `release/$LABEL`: `git submodule update --remote` (the `<wf>/jupyter`
   pointers move to the pushed commits), commit the edits plus the pointer bumps
   (`git add <wf>/jupyter`), push. Every touched flavour's tests start on the branch,
   for all 19 workflows in parallel (docs/ci.md §1.1b).
4. Watch with `gh run list --branch release/$LABEL` / `gh run watch`. For each failure:
   `gh run view --log-failed`, compare with docs/testing.md §1.5b, explain the cause in
   plain words, propose a fix, push it to the branch after the user agrees. macOS
   "job not acquired" cancellations are GitHub capacity, not failures: re-run them.
5. Binder (docs/ci.md §1.1i): mybinder.org builds from GitHub `main` of the jupyter repos,
   so it can only be tested once they are merged (step 6), not on the branch. Then run
   `gh workflow run binder-check.yaml -f wf_names=<the batch's wfs>` (local repo2docker build
   under 2 GB + the real service) and watch it like step 4. Each binder env must keep a
   `python=3.1x` line (the same Python as the batch's tutorial env solves with; flexdyn 3.12).

## 6. Merge and publish (GATE 3)

GATE 3: all green (or every red explained and accepted by the user). Then:

1. Merge `release/$LABEL` into `main` WITHOUT `[skip ci]`: the `docker/VERSION` change
   starts the publish chain for every image (docker e2e, then publish only if green),
   tagged `$LABEL` + `latest`. Watch `publish-ghcr.yaml` to the end.
2. `gh workflow enable jupyter-sync.yaml`.
3. WorkflowHub (follow `.claude/skills/workflowhub-submission/SKILL.md`): audit with
   `wfh_stage.py --version $LABEL --dry-run`, then
   `gh workflow run workflowhub-publish.yml -f version=$LABEL -f target=production
   -f tutorials=<one wf>/` first, check it on workflowhub.eu with the user, then the
   rest (no filter). Write the ids of NEW entries into `workflowhub.manifest.yml`
   (release-follow-up commit). Then the DOIs of the new versions with
   `workflowhub-doi.yml` (the workflowhub-submission skill's "DOIs": check, one entry,
   then the rest with `expect_name=$LABEL`); ask the user before minting, DOIs are permanent.
4. bio.tools: `gh workflow run biotools-update.yml -f version=$LABEL` (dry run: read the
   summary, every entry must say `valid`, or `not checked` for the DNA helical parameters
   entry), then the same with `-f apply=true`. It adds the
   version, the WorkflowHub links of every flavour, the GitHub folder and the GHCR image;
   it keeps a backup of each record (job artifact). "NO PERMISSION" = the entry's owner
   must add the job's account (the bio.tools user of `BIOTOOLS_TOKEN`) as an editor; "not checked" = the SDU firewall in
   front of bio.tools blocks the check-only address of that entry (the DNA one), so the
   apply run saves it directly and bio.tools checks it on save; "BLOCKED" = the firewall
   refused the save too: edit it by hand on the website. Report dead links.
5. Record what broke and how it was fixed in `docs/testing.md` §1.5b, and update the
   user's memory notes (e.g. the temporary Python pin is gone).

## Never

- edit version strings by hand, or "fix" a `check` problem by inventing an image tag;
- push, merge, publish or switch workflows off/on without the matching gate;
- add `[skip ci]` to the release merge (it must publish), or a workflow-level
  `concurrency:` to a test/publish workflow (AGENTS.md);
- downgrade a Galaxy tool version or a deliberate pin without the user's decision.
