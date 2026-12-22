#!/usr/bin/env python3
"""Summarise the weekly scheduled test round into one issue ("Drift: weekly tests").

For each test workflow of the weekly round (docs/ci.md §1.1c) it takes the latest
completed run started by the schedule, lists the failed and cancelled test jobs with
links, and compares the failed set with the previous scheduled run of the same
workflow. A failed job that passed in a later run on main (a merged fix, a run by hand)
counts as fixed, not as failed.

Writes into --out: issue_body.md (current state of the whole round), comment.md (only
when the TRIGGER workflow's failed set changed; empty otherwise), status.json.

Needs the gh CLI (GH_TOKEN). Usage:
  python3 weekly_report.py --repo OWNER/NAME --out DIR [--trigger FILE] [--event schedule]
"""
import argparse
import fnmatch
import json
import os
import subprocess

ROUND = [  # (workflow file, day, what)
    ("python-tests.yaml", "Mon", "Python, with conda (Linux and Mac)"),
    ("python-container-tests.yaml", "Tue", "Python, with containers"),
    ("cwl-tests.yaml", "Wed", "CWL"),
    ("airflow-tests.yaml", "Wed", "Airflow"),
    ("nextflow-tests.yaml", "Thu", "Nextflow"),
    ("flavour-tests.yaml", "Thu", "Docker images (built and tested, not published)"),
    ("jupyter-tests.yaml", "Fri", "Jupyter notebooks"),
    ("galaxy-tests.yaml", "Sat", "Galaxy (tools installed on the BioBB Galaxy server)"),
    ("colab-check.yaml", "Sat", "Notebooks in Google Colab"),
    ("macos-notebooks.yaml", "Sun", "Notebooks on a real Mac"),
    ("binder-check.yaml", "Sun", "Notebooks built and run as on mybinder.org (and the real service probed)"),
]


def short_name(job):
    """'biobb_wf_md_setup (ubuntu-latest)' -> 'md_setup (Linux)'."""
    n = job.replace("biobb_wf_", "")
    for a, b in (("(ubuntu-latest)", "(Linux)"), ("(macos-latest)", "(Mac)"), ("(macOS)", "(Mac)")):
        n = n.replace(a, b)
    return n


def links(d):
    return ", ".join(f"[{short_name(n)}]({u})" for n, u in sorted(d.items()))


def nice_date(iso):
    import datetime
    try:
        d = datetime.date.fromisoformat(iso[:10])
        return f"{d.day} {d:%b}"
    except ValueError:
        return iso[:10]


BAD = {"failure", "timed_out", "startup_failure"}
BOT_STARTED = {"colab-check.yaml"}  # also counts its runs started by drift-daily.yaml
# jobs that pick what to test (detect.yaml in the flavour tests, "Select notebooks" in the
# Colab and Mac checks): a failure is reported, a success is not a passed test
HELPER_JOBS = ("Detect workflows", "Select notebooks")
KNOWN_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "known_failures.tsv")
# tests that can pass without testing anything: when the BioBB Galaxy server does not
# answer, common/galaxy/galaxy_wf.py passes with a warning annotation of this title
MAY_NOT_CHECK = {"galaxy-tests.yaml"}
NOT_CHECKED_TITLE = "Not checked"


def load_known(path=KNOWN_FILE):
    """[(workflow file, job glob, reason)] from known_failures.tsv."""
    out = []
    if os.path.isfile(path):
        for line in open(path):
            if line.startswith("#") or not line.strip():
                continue
            parts = line.rstrip("\n").split("\t")
            if len(parts) >= 3:
                out.append((parts[0], parts[1], parts[2]))
    return out


def known_reason(known, wf, job):
    name = job.replace("biobb_wf_", "")
    for kwf, pat, reason in known:
        if kwf == wf and (fnmatch.fnmatch(name, pat) or fnmatch.fnmatch(job, pat)):
            return reason
    return None


BRANCH = "main"
# runs any flavour by hand, with the same job names as the flavour's own workflow
ANY_FLAVOUR = "flavour-tests.yaml"
# runs by hand of these can test something else than main (inputs ref, image, brew, ...):
# only their push runs can show that a test is fixed
HAND_RUN_DIFFERS = {"colab-check.yaml", "macos-notebooks.yaml", "binder-check.yaml"}


def gh(*args):
    out = subprocess.run(["gh", *args], capture_output=True, text=True, check=True).stdout
    return json.loads(out) if out.strip() else []


def runs(repo, wf, event, n=2):
    fields = "databaseId,conclusion,status,createdAt,url"
    rs = gh("run", "list", "--repo", repo, "--workflow", wf, "--event", event, "--limit", "10",
            "--json", fields)
    if wf in BOT_STARTED and event == "schedule":
        # the daily check starts the Colab check by itself when Colab changes
        rs += gh("run", "list", "--repo", repo, "--workflow", wf, "--event", "workflow_dispatch",
                 "--user", "github-actions[bot]", "--limit", "10", "--json", fields)
        rs.sort(key=lambda r: r["createdAt"], reverse=True)
    return [r for r in rs if r["status"] == "completed"][:n]


def not_checked(repo, job_id):
    """True if the job left a "Not checked" warning: it passed without testing anything."""
    try:
        anns = gh("api", f"repos/{repo}/check-runs/{job_id}/annotations?per_page=100")
    except subprocess.CalledProcessError:
        return False  # annotations not readable: counted as passed, as before
    return any(a.get("title") == NOT_CHECKED_TITLE for a in anns or [])


def jobs(repo, run_id, wf=""):
    """Failed and cancelled jobs ({name: url}), the number passed, and the passed jobs
    that tested nothing ({name: url}; only looked for in MAY_NOT_CHECK workflows)."""
    js = gh("run", "view", str(run_id), "--repo", repo, "--json", "jobs")["jobs"]
    failed, cancelled, unchecked, ok = {}, {}, {}, 0
    for j in js:
        name = j["name"].split(" / ")[0]
        if name.startswith(HELPER_JOBS):
            if j["conclusion"] in BAD:
                failed[name] = j["url"]
            continue
        if j["conclusion"] in BAD:
            failed[name] = j["url"]
        elif j["conclusion"] == "cancelled":
            cancelled[name] = j["url"]
        elif j["conclusion"] == "success":
            if wf in MAY_NOT_CHECK and not_checked(repo, j["databaseId"]):
                unchecked[name] = j["url"]
            else:
                ok += 1
    return failed, cancelled, ok, unchecked


def fixed_since(repo, wf, failed, after, before=None):
    """The failed jobs ({name: url}) that passed in a later run on main: {name: url of the
    job that passed}. Looks at the runs created after `after` (and before `before`); the
    newest result of each job counts, so a job that failed again is not fixed."""
    # a helper job that works again does not mean the tests it should have started passed
    left = {n for n in failed if not n.startswith(HELPER_JOBS)}
    if not left:
        return {}
    later = []
    for f in sorted({wf, ANY_FLAVOUR}):
        events = {"push"} if f in HAND_RUN_DIFFERS else {"push", "workflow_dispatch"}
        rs = gh("run", "list", "--repo", repo, "--workflow", f, "--branch", BRANCH,
                "--created", f">={after}", "--limit", "50",
                "--json", "databaseId,status,event,createdAt")
        later += [r for r in rs if r["status"] == "completed" and r["event"] in events
                  and r["createdAt"] > after and (before is None or r["createdAt"] < before)]
    fixed = {}
    for r in sorted(later, key=lambda r: r["createdAt"], reverse=True):
        if not left:
            break
        for j in gh("run", "view", str(r["databaseId"]), "--repo", repo, "--json", "jobs")["jobs"]:
            name = j["name"].split(" / ")[0]
            if name not in left:
                continue
            if j["conclusion"] in BAD:
                left.discard(name)
            elif j["conclusion"] == "success" and not (
                    wf in MAY_NOT_CHECK and not_checked(repo, j["databaseId"])):
                left.discard(name)
                fixed[name] = j["url"]
    return fixed


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--repo", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--trigger", default="")
    ap.add_argument("--event", default="schedule")
    args = ap.parse_args()

    rows, total_failed, comment = [], 0, []
    known = load_known()
    for wf, day, what in ROUND:
        rs = runs(args.repo, wf, args.event)
        if not rs:
            rows.append((day, what, wf, None, {}, {}, 0, {}, {}, {}))
            continue
        failed, cancelled, ok, unchecked = jobs(args.repo, rs[0]["databaseId"], wf)
        knownf = {n: u for n, u in failed.items() if known_reason(known, wf, n)}
        failed = {n: u for n, u in failed.items() if n not in knownf}
        fixed = fixed_since(args.repo, wf, failed, rs[0]["createdAt"])
        failed = {n: u for n, u in failed.items() if n not in fixed}
        total_failed += len(failed)
        rows.append((day, what, wf, rs[0], failed, cancelled, ok, knownf, unchecked, fixed))
        if wf == args.trigger:
            prev_failed = jobs(args.repo, rs[1]["databaseId"])[0] if len(rs) > 1 else {}
            prev_failed = {n: u for n, u in prev_failed.items() if not known_reason(known, wf, n)}
            if failed and prev_failed:  # fixed in between and broken again = a new failure
                again = fixed_since(args.repo, wf, prev_failed, rs[1]["createdAt"], rs[0]["createdAt"])
                prev_failed = {n: u for n, u in prev_failed.items() if n not in again}
            new = sorted(set(failed) - set(prev_failed))
            if len(rs) == 1 and failed:
                new = sorted(failed)
            if new:  # only a NEW failure comments (each comment emails the user)
                comment.append(f"### 🔴 {what}: something needs fixing — [run]({rs[0]['url']})\n")
                if len(rs) == 1:  # no earlier scheduled run to compare with
                    comment.append("First scheduled run of these tests; these fail: " +
                                   links({n: failed[n] for n in new}) + "\n")
                else:
                    comment.append("These tests passed last time and fail now: " +
                                   links({n: failed[n] for n in new}) + "\n")
                still = sorted(set(failed) & set(prev_failed))
                if still:
                    comment.append("Already failing before (no change): " +
                                   ", ".join(short_name(n) for n in still) + "\n")
                comment.append("Claude will add its explanation and a proposed fix below in a few minutes.\n")

    n_fail_flavours = sum(1 for r in rows if r[4])
    n_known = sum(len(r[7]) for r in rows)
    n_unchecked = sum(len(r[8]) for r in rows)
    n_fixed = sum(len(r[9]) for r in rows)
    extras = ([f"{n_fixed} fixed since"] if n_fixed else []) + \
             ([f"{n_known} known failure{'s' if n_known != 1 else ''}"] if n_known else []) + \
             ([f"{n_unchecked} not checked"] if n_unchecked else [])
    head = (f"## 🔴 Last weekly round: {total_failed} test{'s' if total_failed != 1 else ''} failing"
            f" in {n_fail_flavours} flavour{'s' if n_fail_flavours != 1 else ''}"
            if total_failed else
            (f"## 🟢 Last weekly round: nothing new failing ({', '.join(extras)}, see the table)"
             if extras else "## 🟢 Last weekly round: all tests pass"))
    b = [head, "",
         "Every day one flavour of the tests runs on a timetable; this table shows the latest "
         "result of each. A red result usually means something outside our code changed (conda "
         "packages, GitHub's machines, Colab): the \"Drift: daily check\" issue often shows what.", "",
         "| Day | Tests | Last run | Result |", "| --- | --- | --- | --- |"]
    stale = []
    for day, what, wf, run, failed, cancelled, ok, knownf, unchecked, fixed in rows:
        if not run:
            b.append(f"| {day} | {what} | not run yet | |")
            continue
        total = ok + len(failed) + len(knownf) + len(unchecked) + len(fixed)
        if failed:
            res = f"🔴 {len(failed)} of {total} failed: {links(failed)}"
        elif knownf:
            res = f"🟢 {ok} passed" if ok else "🟢"
        elif (unchecked or fixed) and not ok:
            res = ""
        else:
            res = f"🟢 {ok} passed" if ok else "🟢 nothing to test"
        if knownf:
            reasons = sorted({known_reason(known, wf, n) for n in knownf})
            res += f"; ⚪ {len(knownf)} known failure{'s' if len(knownf) != 1 else ''}, not counted: " + \
                   "; ".join(reasons)
        elif any(k[0] == wf for k in known) and ok:
            stale.append(what)
        if unchecked:
            who = f"all {total}" if len(unchecked) == total else links(unchecked)
            note = f"⚪ not checked, the server did not answer: {who}"
            res = f"{res}; {note}" if res else note
        if fixed:
            note = f"✅ {len(fixed)} failed, then passed on `{BRANCH}`: {links(fixed)}"
            res = f"{res}; {note}" if res else note
        if cancelled:
            res += f" ({len(cancelled)} cancelled)"
        b.append(f"| {day} | {what} | [{nice_date(run['createdAt'])}]({run['url']}) | {res} |")
    if stale:
        b += ["", "ℹ️ Listed as known failures but passing now: " + ", ".join(stale) +
              ". Remove their line from `common/drift/known_failures.tsv`."]
    if n_unchecked:
        b += ["", "⚪ Not checked: the test could not reach the server it checks (the BioBB Galaxy "
              "server was down) and passed without checking anything. The next run checks again."]
    b += ["", f"This issue closes by itself when nothing is red. A failed test counts as fixed when the "
          f"same test passes later on `{BRANCH}`, for example after a fix is merged."]
    b += ["", "<sub>Cancelled is not failed: a push cancels the scheduled run of the same tests (the "
          "push run tests the newer code), and Mac jobs are cancelled when GitHub has no Mac free. "
          f"Updated after every scheduled run, and after test runs on `{BRANCH}`, by "
          "`drift-weekly-report.yaml`; how it works: "
          "`docs/ci.md` §1.1c.</sub>", ""]

    os.makedirs(args.out, exist_ok=True)
    open(os.path.join(args.out, "issue_body.md"), "w").write("\n".join(b))
    open(os.path.join(args.out, "comment.md"), "w").write("\n".join(comment))
    status = {"red": total_failed, "notable": bool(comment)}
    json.dump(status, open(os.path.join(args.out, "status.json"), "w"))
    print(json.dumps(status))


if __name__ == "__main__":
    main()
