#!/usr/bin/env python3
"""Ask the real mybinder.org to build and start a tutorial repo, and wait for "ready".

Streams https://mybinder.org/build/gh/<owner>/<repo>/<ref> (server-sent events) and
passes when the last phase is "ready" (the server is up; nothing is run in it). A
"failed" phase fails with the build's last messages. Binder is a shared, sometimes flaky
service, so one failed attempt is retried once after a pause; a build that mybinder.org
already has cached answers "ready" at once (a cached build is a working build).

The ref is the current head of the repo's main branch (git ls-remote), so the result is
about what users get now.

Usage: python3 common/binder/probe_mybinder.py <owner/repo> [--ref REF] [--timeout MIN]
Standard library only. Exit codes: 0 ready, 1 failed/timeout.
"""
import argparse
import json
import subprocess
import sys
import time
import urllib.error
import urllib.request

BASE = "https://mybinder.org/build/gh/{repo}/{ref}"


class Refused(Exception):
    """mybinder.org refused the caller (its address), not the repo."""


def head_of_main(repo):
    out = subprocess.run(["git", "ls-remote", f"https://github.com/{repo}.git", "refs/heads/main"],
                         capture_output=True, text=True, check=True).stdout.split()
    if not out:
        sys.exit(f"no main branch in {repo}")
    return out[0]


def attempt(repo, ref, deadline):
    """One build request: (ok, last messages)."""
    url = BASE.format(repo=repo, ref=ref)
    tail, phase, solver = [], None, []
    try:
        req = urllib.request.Request(url, headers={"Accept": "text/event-stream"})  # 400 without it
        with urllib.request.urlopen(req, timeout=180) as r:  # idle limit; Binder sends keepalives
            for raw in r:
                if time.time() > deadline:
                    return False, tail + ["timeout: the build did not finish in time"]
                line = raw.decode("utf-8", "replace").strip()
                if not line.startswith("data:"):
                    continue
                try:
                    ev = json.loads(line[5:])
                except ValueError:
                    continue
                phase = ev.get("phase", phase)
                msg = (ev.get("message") or "").rstrip()
                if msg:
                    tail = (tail + [msg])[-25:]
                    if any(k in msg for k in ("libmamba", "incompatible", "not installable", "nothing provides")):
                        solver = (solver + [msg.strip()[:200]])[:12]
                if phase in ("ready", "failed"):
                    return phase == "ready", (["conda solver messages:"] + solver if solver and phase == "failed" else []) + tail
    except urllib.error.HTTPError as e:  # the body is an event with the reason
        body = e.read().decode("utf-8", "replace").strip()
        if e.code == 403 and "not allowed" in body:
            # mybinder.org refuses some cloud address ranges ("Requests from AWS are not
            # allowed", 2026-12-04), and some GitHub runners have them: not a verdict on
            # the repo
            raise Refused(body) from None
        return False, tail + [f"HTTP {e.code}: {body[:300]}"]
    except Exception as e:  # connection reset, idle timeout ...
        return False, tail + [f"connection problem: {e}"]
    return False, tail + [f"the stream ended in phase {phase!r} without 'ready'"]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("repo", help="owner/repo on GitHub")
    ap.add_argument("--ref", default="")
    ap.add_argument("--timeout", type=float, default=60, help="minutes per attempt")
    a = ap.parse_args()
    ref = a.ref or head_of_main(a.repo)
    print(f"{a.repo} @ {ref[:8]}: asking mybinder.org to build it")
    for n in (1, 2):
        try:
            ok, tail = attempt(a.repo, ref, time.time() + a.timeout * 60)
        except Refused as e:
            print(f"::warning::mybinder.org refused this runner, {a.repo} NOT checked: {str(e)[:200]}")
            print("INCONCLUSIVE: not a failure of the repo; re-run the job (another runner may be allowed)")
            return 0
        if ok:
            print(f"PASS: {a.repo} is ready on mybinder.org" + (" (second attempt)" if n == 2 else ""))
            return 0
        print(f"attempt {n} failed; last messages:\n  " + "\n  ".join(tail[-15:]))
        if n == 1:
            print("retrying once in 120 s (Binder is a shared service)")
            time.sleep(120)
    print(f"FAIL: {a.repo} does not build/start on mybinder.org")
    return 1


if __name__ == "__main__":
    sys.exit(main())
