#!/usr/bin/env python3
"""Check and update the Galaxy flavour (<wf>/galaxy/*.ga) against the BioBB Galaxy server.

The .ga workflows run on https://biobb.usegalaxy.es (INB), where the biobb tools are
installed as local tools (ids such as biobb_io_pdb_ext, no ToolShed repository). The
server keeps ONE version of each tool, the latest, so a workflow is runnable only if
every tool it uses exists there; a step whose tool_version is older than the server's
makes Galaxy warn and upgrade the step on import.

Subcommands (no account needed; anonymous read-only API calls):
  check  [WF ...]   every tool of every step exists on the server; lists version
                    differences in both directions:
                      "server newer"  the .ga can be updated (`update`)
                      "server behind" the SERVER needs the newer tool (ask its admins);
                                      never fixed by downgrading the .ga
                    Exit 1 if a tool is missing (the workflow cannot run), 0 otherwise.
                    --strict: also exit 1 when the server is behind.
  update [WF ...]   raise each step's tool_version (and the version inside a ToolShed
                    tool_id/content_id) to the server's version when the server's is
                    NEWER; never downgrades. Writes the .ga back with
                    the same layout (4-space JSON). Galaxy's own upgrade of the step's
                    parameters happens when the workflow is imported on the server; the
                    run test (tests/galaxy/run_test.sh with GALAXY_API_KEY) checks that.

  run WF [--timeout MIN]
                    needs env GALAXY_API_KEY (an account on the server): imports the .ga,
                    runs it in a new history (the BioBB workflows fetch their own inputs,
                    no upload needed), waits until every job finishes, then deletes the
                    workflow and purges the history. Exit 1 if any job fails or on timeout.
                    Steps whose newer server tool has parameters the .ga lacks are
                    reported (warning) and run with the tools' defaults
                    (allow_tool_state_corrections).

  --server URL     default https://biobb.usegalaxy.es   (env GALAXY_URL overrides)

Server outages (INB's server often answers 502 for hours): a request that gets a 5xx or
429, times out, cannot connect or gets no JSON back is tried again after 15, 30, 60 and
120 s (env GALAXY_RETRY_DELAYS="15,30,60,120"). If the server still does not answer,
`check` and `run` print a warning titled "Not checked" and exit 0: an outage says
nothing about the .ga files, so it must not turn CI red (the weekly report,
common/drift/weekly_report.py, shows those jobs as "not checked"). A missing tool, or
with --strict a server that is behind, still exits 1. `update` exits 1.

Stdlib only.
"""
import argparse
import glob
import http.client
import json
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
UA = {"User-Agent": "biobb-workflows-galaxy-check"}
_cache = {}
# seconds to wait before each new try of a request that failed because of the server
RETRY_DELAYS = [int(x) for x in os.environ.get("GALAXY_RETRY_DELAYS", "15,30,60,120").split(",")
                if x.strip()]
# title of the outage warning; common/drift/weekly_report.py looks for it
NOT_CHECKED = "Not checked"


class ServerUnavailable(Exception):
    """The server kept failing (5xx, timeout, no connection, no JSON) after every retry."""


def transient(exc):
    """True when the server failed to answer; False for an answer such as 404 (no such tool)."""
    if isinstance(exc, urllib.error.HTTPError):
        return exc.code >= 500 or exc.code == 429
    # URLError, timeouts and connection resets are OSErrors; ValueError: not JSON
    return isinstance(exc, (OSError, http.client.HTTPException, ValueError))


def describe(exc):
    if isinstance(exc, urllib.error.HTTPError):
        return f"HTTP {exc.code} {exc.reason}"
    if isinstance(exc, urllib.error.URLError):
        return f"no connection: {exc.reason}"
    return f"{type(exc).__name__}: {exc}"


def get_json(url, timeout=60):
    """GET url as JSON, retrying failures of the server (RETRY_DELAYS); ServerUnavailable
    if they go on. Other HTTP errors (404...) are raised as they are."""
    delays = [0] + RETRY_DELAYS
    for i, delay in enumerate(delays):
        time.sleep(delay)
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=timeout) as r:
                return json.loads(r.read().decode())
        except Exception as e:
            if not transient(e):
                raise
            err = describe(e)
            more = f"; trying again in {delays[i + 1]} s" if i + 1 < len(delays) else ""
            print(f"  {url}: {err}{more}", flush=True)
    raise ServerUnavailable(f"{err}, {len(delays)} tr{'y' if len(delays) == 1 else 'ies'}")


def server_version(server):
    """The server's Galaxy version: one cheap request, ServerUnavailable when it is down."""
    d = get_json(f"{server}/api/version", timeout=30)
    if not isinstance(d, dict):
        return "?"
    return str(d.get("version_major", "?")) + (f".{d['version_minor']}" if d.get("version_minor") else "")


def not_checked(server, err, what):
    """Warning annotation for a check or run that an outage of the server prevented."""
    msg = (f"{server} did not answer ({err}): {what}. An outage of the server says nothing "
           f"about the .ga files, so this passes; the next run checks again.")
    print(f"::warning title={NOT_CHECKED}::" + msg.replace("%", "%25").replace("\r", " ").replace("\n", " "))


def tool_info(server, tool_id):
    """{'version': ..., 'versions': [...]} or None if the server does not have it."""
    if tool_id in _cache:
        return _cache[tool_id]
    url = f"{server}/api/tools/{urllib.parse.quote(tool_id, safe='')}"
    try:
        d = get_json(url)
        info = {"version": d.get("version"), "versions": d.get("versions") or [d.get("version")]}
    except urllib.error.HTTPError as e:
        if e.code in (400, 404):
            info = None
        else:
            raise
    _cache[tool_id] = info
    return info


def base_id(tool_id):
    """ToolShed ids end with /<version>; the server lists them without it."""
    if "/repos/" in tool_id:
        return tool_id.rsplit("/", 1)[0]
    return tool_id


def ga_files(wfs):
    wfs = wfs or sorted(d for d in os.listdir(ROOT) if d.startswith("biobb_wf_"))
    out = []
    for wf in wfs:
        out += sorted(glob.glob(os.path.join(ROOT, wf, "galaxy", "*.ga")))
    return out


def tool_steps(ga):
    return [s for s in ga["steps"].values() if s.get("type") == "tool"]


def vtuple(v):
    import re
    return tuple(int(x) for x in re.findall(r"\d+", str(v or "0")))


def lookup(server, step):
    tid = step["tool_id"]
    info = tool_info(server, tid)
    if info is None and "/repos/" in tid:
        info = tool_info(server, base_id(tid))
    return info


def cmd_check(args):
    try:
        print(f"{args.server}: Galaxy {server_version(args.server)}")
    except ServerUnavailable as e:
        not_checked(args.server, e, "the tools were not checked")
        return 0
    missing_total, drift_total, outage = 0, 0, None
    files = ga_files(args.wf)
    for n, f in enumerate(files):
        ga = json.load(open(f))
        missing, newer, behind = [], {}, {}
        try:
            for s in tool_steps(ga):
                info = lookup(args.server, s)
                if info is None:
                    missing.append(s["tool_id"])
                elif s.get("tool_version") not in info["versions"]:
                    pair = (s.get("tool_version"), info["version"])
                    (newer if vtuple(pair[1]) > vtuple(pair[0]) else behind)[s["tool_id"]] = pair
        except ServerUnavailable as e:
            outage = e  # the server went down during the check: what was found so far counts
        rel = os.path.relpath(f, ROOT)
        status = ("MISSING TOOLS" if missing else "NOT CHECKED" if outage else
                  "server behind" if behind else "can update" if newer else "ok")
        print(f"{status:14} {rel}: {len(tool_steps(ga))} tool steps, {len(set(missing))} missing, "
              f"{len(newer)} server newer, {len(behind)} server behind")
        for t in sorted(set(missing)):
            print(f"::error::{rel}: tool {t} is not installed on {args.server}")
        for t, (a, b) in sorted(newer.items()):
            print(f"    server newer   {t}: workflow {a} -> server {b}")
        for t, (a, b) in sorted(behind.items()):
            print(f"    server behind  {t}: workflow {a}, server only has {b}")
        missing_total += len(set(missing))
        drift_total += len(behind)
        if outage:
            not_checked(args.server, outage, "only partly checked: " +
                        ", ".join(os.path.relpath(x, ROOT) for x in files[n:]))
            break
    print(f"\n{missing_total} missing tool(s), {drift_total} step(s) where the server is behind"
          + ("; stopped by the outage" if outage else ""))
    return 1 if missing_total or (args.strict and drift_total) else 0


def cmd_update(args):
    try:
        return update_files(args)
    except ServerUnavailable as e:
        # a .ga is written only after all its steps were looked up: none is half-updated
        print(f"::error::{args.server} did not answer ({e}): update stopped; the files listed above "
              f"are done, run it again when the server is back")
        return 1


def update_files(args):
    changed_files = 0
    for f in ga_files(args.wf):
        text = open(f).read()
        ga = json.loads(text)
        n = 0
        for s in tool_steps(ga):
            info = lookup(args.server, s)
            if info is None:
                print(f"::warning::{os.path.relpath(f, ROOT)}: {s['tool_id']} not on the server, left as is")
                continue
            new = info["version"]
            if s.get("tool_version") == new or vtuple(new) < vtuple(s.get("tool_version")):
                continue
            s["tool_version"] = new
            if "/repos/" in s["tool_id"]:
                s["tool_id"] = base_id(s["tool_id"]) + "/" + new
                if s.get("content_id"):
                    s["content_id"] = s["tool_id"]
            n += 1
        if n:
            changed_files += 1
            if not args.dry_run:
                with open(f, "w") as fh:
                    fh.write(json.dumps(ga, indent=4, ensure_ascii=False) + ("\n" if text.endswith("\n") else ""))
        print(f"{os.path.relpath(f, ROOT)}: {n} step(s) {'would be ' if args.dry_run else ''}updated")
    print(f"\n{changed_files} file(s) {'would change' if args.dry_run else 'changed'}")
    return 0


def api(server, method, path, payload=None, quiet=False):
    key = os.environ["GALAXY_API_KEY"]
    data = json.dumps(payload).encode() if payload is not None else None
    req = urllib.request.Request(f"{server}/api/{path}", data=data, method=method,
                                 headers={**UA, "x-api-key": key, "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=120) as r:
            body = r.read().decode()
            return json.loads(body) if body.strip() else {}
    except urllib.error.HTTPError as e:
        # Galaxy explains a refusal in the body (e.g. which tool versions are missing)
        detail = e.read().decode(errors="replace")[:4000]
        e.detail = detail
        if not quiet:
            print(f"::error::{method} /api/{path}: HTTP {e.code}: {detail}")
        raise


def report_failed_jobs(server, invocation_id):
    """Print tool, exit code and the end of stderr/stdout of each failed job (the history
    is purged afterwards, so this is the only record)."""
    try:
        jobs = api(server, "GET", f"jobs?invocation_id={invocation_id}&state=error&limit=20", quiet=True)
    except Exception as e:
        print(f"  could not list the failed jobs: {e}")
        return
    for j in jobs:
        try:
            d = api(server, "GET", f"jobs/{j['id']}?full=true", quiet=True)
        except Exception as e:
            print(f"  job {j.get('id')}: details not available ({e})")
            continue
        print(f"::group::failed job: {d.get('tool_id')} {d.get('tool_version', '')} (exit code {d.get('exit_code')})")
        for key in ("tool_stderr", "tool_stdout", "job_stderr", "job_messages"):
            val = d.get(key)
            if val:
                text = val if isinstance(val, str) else json.dumps(val)
                print(f"--- {key} (last 3000 chars)")
                print(text[-3000:])
        print("::endgroup::")


def cmd_run(args):
    if not os.environ.get("GALAXY_API_KEY"):
        print("GALAXY_API_KEY is not set (in CI: secret missing or repository variable GALAXY_RUN not 'true'): run test skipped")
        return 0
    files = ga_files([args.wf])
    if not files:
        print(f"no .ga in {args.wf}/galaxy")
        return 1
    try:
        print(f"{args.server}: Galaxy {server_version(args.server)}")
    except ServerUnavailable as e:
        not_checked(args.server, e, "the workflow was not run")
        return 0
    failed = 0
    for f in files:
        ga = json.load(open(f))
        name = f"CI test {os.path.basename(f)} {time.strftime('%Y-%m-%d %H:%M')}"
        ga["name"] = name
        wf = api(args.server, "POST", "workflows", {"workflow": ga, "publish": False})
        hist = None
        try:
            payload = {"history": f"hist_name={name}", "inputs": {}}
            try:
                inv = api(args.server, "POST", f"workflows/{wf['id']}/invocations", payload, quiet=True)
            except urllib.error.HTTPError as e:
                # The server's tools are newer than the .ga's tool_version and some steps
                # lack a parameter the new version added. Galaxy refuses such a workflow
                # unless asked to fill the gaps with the tools' defaults (what saving it
                # in the Galaxy editor does). Report the gaps, then run with defaults.
                if e.code != 400 or "upgrade messages" not in getattr(e, "detail", ""):
                    print(f"::error::POST invocations: HTTP {e.code}: {getattr(e, 'detail', '')}")
                    raise
                try:
                    gaps = json.loads(e.detail).get("err_data", {})
                except ValueError:
                    gaps = e.detail
                print(f"::warning::{os.path.relpath(f, ROOT)}: steps with parameters missing for the "
                      f"server's tool version, run with the tools' defaults: {json.dumps(gaps)}")
                payload["allow_tool_state_corrections"] = True
                inv = api(args.server, "POST", f"workflows/{wf['id']}/invocations", payload)
            hist = inv.get("history_id")
            print(f"{os.path.relpath(f, ROOT)}: invocation {inv['id']} started")
            deadline = time.time() + args.timeout * 60
            while True:
                summary = api(args.server, "GET", f"invocations/{inv['id']}/jobs_summary")
                states = summary.get("states", {})
                state = api(args.server, "GET", f"invocations/{inv['id']}").get("state")
                busy = sum(n for st, n in states.items() if st in ("new", "queued", "running", "waiting", "upload"))
                bad = sum(n for st, n in states.items() if st in ("error", "failed", "deleted"))
                print(f"  invocation {state}, jobs {states}")
                if state in ("failed", "cancelled") or bad:
                    print(f"::error::{os.path.relpath(f, ROOT)}: workflow run failed ({state}, {states})")
                    report_failed_jobs(args.server, inv["id"])
                    failed += 1
                    break
                if state == "scheduled" and not busy:
                    print("  all jobs finished OK")
                    break
                if time.time() > deadline:
                    print(f"::error::{os.path.relpath(f, ROOT)}: timeout after {args.timeout} min")
                    failed += 1
                    break
                time.sleep(60)
        finally:
            try:
                api(args.server, "DELETE", f"workflows/{wf['id']}")
                if hist:
                    api(args.server, "DELETE", f"histories/{hist}", {"purge": True})
            except Exception as e:
                print(f"::warning::cleanup failed: {e}")
    return 1 if failed else 0


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--server", default=os.environ.get("GALAXY_URL", "https://biobb.usegalaxy.es"))
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("check")
    s.add_argument("wf", nargs="*")
    s.add_argument("--strict", action="store_true")
    s = sub.add_parser("run")
    s.add_argument("wf")
    s.add_argument("--timeout", type=int, default=600, help="minutes")
    s = sub.add_parser("update")
    s.add_argument("wf", nargs="*")
    s.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()
    args.server = args.server.rstrip("/")
    return {"check": cmd_check, "update": cmd_update, "run": cmd_run}[args.cmd](args)


if __name__ == "__main__":
    sys.exit(main())
