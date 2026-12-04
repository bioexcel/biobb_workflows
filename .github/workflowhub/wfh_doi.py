#!/usr/bin/env python3
"""Freeze WorkflowHub workflow versions and mint their DOIs.

WorkflowHub (SEEK) mints a DOI only for a version that is FROZEN and public, and only
for a user who can MANAGE the entry. A release uploads each new version through
/workflows/submit (wfh_submit.py), which freezes the previous version and leaves the new
one open, so after a release every new version needs "Freeze version" and then
"Generate a DOI". The documented JSON API has neither, so this script calls the two
actions the website's buttons call, authenticated with the API token (SEEK accepts the
token on every action, and skips its form-forgery check for JSON requests):
  POST /workflows/<id>/git/<version>/freeze    git_version[name]=<the version's own name>
  POST /workflows/<id>/mint_doi?version=<version>
Both answer with a redirect, so every step is checked by reading the entry back.
A DOI is permanent (DataCite): WorkflowHub can retract one only by deleting the entry.

Modes:
  check   read-only: for each version, report has DOI / ready to mint / open (needs
          freezing) / blocked (the website offers this account neither button)
  freeze  freeze the open versions that have no DOI
  mint    freeze if needed, then mint
Entries: "manifest" = the latest version of every non-skipped entry of
workflowhub.manifest.yml, and/or comma-separated "id" (latest version) or "id:version".

Env: WORKFLOWHUB_API_TOKEN (the account must manage the entries to mint). Usage:
  python3 wfh_doi.py --mode check --entries manifest
  python3 wfh_doi.py --mode mint --entries 54:9 --expect-name 2026.2 --limit 1
  python3 wfh_doi.py --instance https://dev.workflowhub.eu --mode mint --entries 1756:2
--limit caps how many versions one run changes (default 1; 0 = no cap).
--expect-name: freeze a version only if its name is this (protects against freezing
and minting the wrong version).
Writes wfh_doi_results.json and, in GitHub Actions, a table in the job summary.
Exit 1 if any selected version could not be done. Stdlib only (PyYAML for "manifest").
"""
import argparse
import html
import http.cookiejar
import json
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

UA = "biobb-workflows wfh_doi.py"
PAUSE = 1.0  # seconds between requests: WorkflowHub answers 503 under load


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """Keep the 302 the actions answer with (it is their success reply)."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


# one cookie jar: a failed action stores its message in the session, shown on the next page
OPENER = urllib.request.build_opener(_NoRedirect, urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()))


def call(method, url, token, accept, data=None, tries=4):
    """(status, text). GETs retry on 502/503/504 and network errors; POSTs never retry
    (a retried action could run twice), the caller re-reads the state instead."""
    body = urllib.parse.urlencode(data).encode() if data is not None else None
    headers = {"Accept": accept, "User-Agent": UA, "Authorization": f"Token {token}"}
    if body is not None:
        headers["Content-Type"] = "application/x-www-form-urlencoded"
    if method != "GET":
        tries = 1
    for attempt in range(tries):
        time.sleep(PAUSE)
        req = urllib.request.Request(url, data=body, method=method, headers=headers)
        try:
            with OPENER.open(req, timeout=180) as r:
                return r.status, r.read().decode("utf-8", "replace")
        except urllib.error.HTTPError as e:
            text = e.read().decode("utf-8", "replace") if e.fp else ""
            if e.code in (502, 503, 504) and attempt < tries - 1:
                time.sleep(10 * (attempt + 1))
                continue
            return e.code, text
        except (urllib.error.URLError, TimeoutError) as e:
            if attempt < tries - 1:
                time.sleep(10 * (attempt + 1))
                continue
            return 0, str(e)
    return 0, "no answer"


def entry(inst, wid, token):
    st, text = call("GET", f"{inst}/workflows/{wid}.json", token, "application/json")
    if st != 200:
        raise RuntimeError(f"entry {wid}: HTTP {st}")
    return json.loads(text)["data"]["attributes"]


def version_doi(attrs, v):
    """(doi or None, version exists)."""
    for x in attrs.get("versions") or []:
        if x.get("version") == v:
            return x.get("doi") or None, True
    return None, False


def page(inst, wid, v, token):
    """What the website offers this account on the version page."""
    st, text = call("GET", f"{inst}/workflows/{wid}?version={v}", token, "text/html")
    if st != 200:
        return {"error": f"version page: HTTP {st}"}
    return {
        "freeze": f"/workflows/{wid}/git/{v}/freeze" in text,
        "mint": f"/workflows/{wid}/mint_doi_confirm?version={v}" in text,
        "manage": f"/workflows/{wid}/manage" in text,
        "flash": flash(text),
    }


def flash(text):
    """The error message the website shows after a failed action, if any."""
    m = re.search(r'class="[^"]*alert-danger[^"]*"[^>]*>(.*?)</div>', text, re.S)
    return re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", m.group(1)))).strip() if m else ""


def api_error(text):
    try:
        errs = json.loads(text).get("errors") or []
        return "; ".join(e.get("title") or e.get("detail") or "" for e in errs) or text[:200]
    except Exception:
        return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", text))[:200]


def state_of(doi, p):
    if doi:
        return "has DOI"
    if "error" in p:
        return p["error"]
    if p["mint"]:
        return "ready to mint"
    if p["freeze"]:
        return "open (needs freezing)" + ("" if p["manage"] else "; NO manage rights: minting will be refused")
    return "blocked (neither button offered: no manage/edit rights, not public, or minting off)"


def freeze(inst, wid, v, token, expect_name):
    st, text = call("GET", f"{inst}/workflows/{wid}/git/{v}/freeze", token, "text/html")
    if st != 200:
        return False, f"freeze page: HTTP {st}"
    tag = re.search(r'<input[^>]*name="git_version\[name\]"[^>]*>', text)
    val = re.search(r'value="([^"]*)"', tag.group(0)) if tag else None
    name = html.unescape(val.group(1)) if val else ""
    if not name:
        return False, "freeze page: the version name field was not found"
    if expect_name and name != expect_name:
        return False, f"the version is named {name!r}, not {expect_name!r}: left alone"
    st, text = call("POST", f"{inst}/workflows/{wid}/git/{v}/freeze", token, "application/json",
                    data={"git_version[name]": name})
    if st not in (200, 302):
        return False, f"freeze: HTTP {st}: {api_error(text)}"
    p = page(inst, wid, v, token)
    if p.get("freeze"):
        return False, "still open after the freeze request" + (f": {p['flash']}" if p.get("flash") else "")
    return True, name


def mint(inst, wid, v, token):
    st, text = call("POST", f"{inst}/workflows/{wid}/mint_doi?version={v}", token, "application/json", data={})
    if st not in (200, 302):
        return False, f"mint: HTTP {st}: {api_error(text)}"
    for wait in (0, 5, 15):
        time.sleep(wait)
        doi, _ = version_doi(entry(inst, wid, token), v)
        if doi:
            return True, doi
    p = page(inst, wid, v, token)
    return False, "no DOI after the request" + (f": {p['flash']}" if p.get("flash") else "")


def targets(spec, manifest):
    """[(id, version or None)] in the given order, without duplicates."""
    out = []
    for part in [s.strip() for s in spec.split(",") if s.strip()]:
        if part == "manifest":
            import yaml
            m = yaml.safe_load(open(manifest))
            out += [(int(w["id"]), None) for w in m["workflows"] if w.get("id") and not w.get("skip")]
        elif re.fullmatch(r"\d+(:\d+)?", part):
            wid, _, v = part.partition(":")
            out.append((int(wid), int(v) if v else None))
        else:
            sys.exit(f"bad entry {part!r}: use 'manifest', 'id' or 'id:version'")
    seen, uniq = set(), []
    for t in out:
        if t not in seen:
            seen.add(t)
            uniq.append(t)
    return uniq


def summary(rows, mode, inst):
    out = os.environ.get("GITHUB_STEP_SUMMARY")
    if not out:
        return
    with open(out, "a") as fh:
        fh.write(f"### WorkflowHub DOIs ({mode}, {inst})\n\n| Entry | Version | Before | Result | DOI / message |\n| --- | --- | --- | --- | --- |\n")
        for r in rows:
            fh.write(f"| [{r['id']}]({inst}/workflows/{r['id']}?version={r['version']}) | {r['version']} | "
                     f"{r['before']} | {r['result']} | {r.get('doi') or r.get('message') or ''} |\n")


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--instance", default="https://workflowhub.eu")
    ap.add_argument("--mode", choices=["check", "freeze", "mint"], default="check")
    ap.add_argument("--entries", required=True)
    ap.add_argument("--manifest", default="workflowhub.manifest.yml")
    ap.add_argument("--expect-name", default="")
    ap.add_argument("--limit", type=int, default=1)
    ap.add_argument("--results", default="wfh_doi_results.json")
    a = ap.parse_args()
    token = os.environ.get("WORKFLOWHUB_API_TOKEN")
    if not token:
        sys.exit("WORKFLOWHUB_API_TOKEN is not set")
    inst = a.instance.rstrip("/")
    todo = targets(a.entries, a.manifest)
    print(f"{a.mode}: {len(todo)} version(s) on {inst}" + (f", at most {a.limit} changed" if a.mode != "check" and a.limit else ""))

    rows, changed, failed, seen = [], 0, 0, set()
    for wid, v in todo:
        row = {"id": wid, "version": v, "before": "", "result": "", "doi": None, "message": ""}
        try:
            attrs = entry(inst, wid, token)
            v = row["version"] = v or attrs.get("latest_version")
            if (wid, v) in seen:  # given twice (e.g. "manifest" and "id:version")
                continue
            seen.add((wid, v))
            rows.append(row)
            doi, exists = version_doi(attrs, v)
            if not exists:
                row.update(before="no such version", result="FAILED")
                failed += 1
                continue
            p = page(inst, wid, v, token)
            row["before"] = state_of(doi, p)
            row["title"] = attrs.get("title", "")
            if doi:
                row.update(result="skipped", doi=doi)
            elif a.mode == "check":
                row["result"] = "checked"
            elif a.limit and changed >= a.limit:
                row["result"] = "not done (limit)"
            elif "error" in p:
                row.update(result="FAILED", message=p["error"])
                failed += 1
            else:
                changed += 1
                ok, msg = True, ""
                if p["freeze"]:
                    ok, msg = freeze(inst, wid, v, token, a.expect_name)
                    if ok:
                        msg = f"frozen ({msg})"
                elif not p["mint"] and a.mode == "freeze":
                    ok, msg = False, "not open, nothing to freeze"
                if ok and a.mode == "mint":
                    ok, got = mint(inst, wid, v, token)
                    if ok:
                        row["doi"] = got
                    else:
                        msg = (msg + "; " if msg else "") + got
                row.update(result="done" if ok else "FAILED", message=msg)
                failed += 0 if ok else 1
        except Exception as e:  # one bad entry must not stop the others
            row.update(result="FAILED", message=str(e)[:200])
            if row not in rows:
                rows.append(row)
            failed += 1
        print(f"  {wid}:{row['version']}  {row['before']} -> {row['result']}  {row['doi'] or row['message']}", flush=True)

    json.dump(rows, open(a.results, "w"), indent=1)
    summary(rows, a.mode, inst)
    counts = {}
    for r in rows:
        counts[r["result"]] = counts.get(r["result"], 0) + 1
    print("result:", ", ".join(f"{k} {n}" for k, n in sorted(counts.items())))
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
