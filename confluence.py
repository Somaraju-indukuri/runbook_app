"""Confluence storage layer for the Runbook app.

Each runbook = one Confluence page under the parent page.
The structured JSON lives in a content property (source of truth);
the page body is regenerated from it on every save.
"""
import html
import os
import re
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone

import requests

# ---------- config (Codespaces secrets) ----------
_missing = [k for k in ("CONF_URL", "CONF_TOKEN", "CONF_RUNBOOK_SPACE", "CONF_RUNBOOK_PARENT_ID") if not os.environ.get(k)]
MODE = os.environ.get("CONF_AUTH_MODE", "cloud").lower()      # "cloud" or "datacenter"
if MODE == "cloud" and not os.environ.get("CONF_EMAIL"):
    _missing.append("CONF_EMAIL")
if _missing:
    raise RuntimeError("Missing environment variables: " + ", ".join(_missing) +
                       ". Set them as Codespaces secrets and restart the Codespace.")

BASE = os.environ["CONF_URL"].rstrip("/")      # Cloud: https://name.atlassian.net/wiki   Data Center: no /wiki
SPACE = os.environ["CONF_RUNBOOK_SPACE"]       # space key of the Runbooks space (not the handover one)
PARENT = os.environ["CONF_RUNBOOK_PARENT_ID"]  # page ID of the "Runbooks" parent page (not the handover one)
PROP = "runbook"
TIMEOUT = 20

# ---------- auth: the ONLY place that differs between Cloud and Data Center ----------
S = requests.Session()
S.headers["Accept"] = "application/json"
if MODE == "datacenter":
    S.headers["Authorization"] = "Bearer " + os.environ["CONF_TOKEN"]      # Personal Access Token
else:
    S.auth = (os.environ["CONF_EMAIL"], os.environ["CONF_TOKEN"])          # email + API token


def _req(method, path, **kw):
    kw.setdefault("timeout", TIMEOUT)
    return S.request(method, BASE + path, **kw)


class Conflict(Exception):
    pass


class NotFound(Exception):
    pass


# ---------- rendering ----------
def _slug(s):
    return re.sub(r"[^a-z0-9]+", "-", (s or "").lower()).strip("-")[:40]


def _esc(s):
    return html.escape(s or "").replace("\n", "<br/>")


def _code(s):
    s = (s or "").replace("]]>", "]]]]><![CDATA[>")
    return ('<ac:structured-macro ac:name="code"><ac:plain-text-body>'
            f"<![CDATA[{s}]]></ac:plain-text-body></ac:structured-macro>")


def render(d):
    p = ["<p><em>Managed by the Runbook app. Please edit through the app, "
         "manual changes here will be overwritten.</em></p>"]
    meta = []
    if d.get("category"):
        meta.append(f"<strong>Category:</strong> {_esc(d['category'])}")
    if d.get("system"):
        meta.append(f"<strong>System:</strong> {_esc(d['system'])}")
    if meta:
        p.append("<p>" + " &nbsp;|&nbsp; ".join(meta) + "</p>")
    if d.get("symptom"):
        p.append(f"<h2>What the user reports</h2><p>{_esc(d['symptom'])}</p>")
    p.append("<h2>Steps</h2><ol>")
    for s in d.get("steps", []):
        li = ""
        if s.get("text"):
            li += f"<p>{_esc(s['text'])}</p>"
        if s.get("cmd"):
            li += _code(s["cmd"])
        for im in s.get("imgs", []):
            li += f'<p><ac:image ac:width="700"><ri:attachment ri:filename="{html.escape(im)}" /></ac:image></p>'
        p.append(f"<li>{li}</li>")
    p.append("</ol>")
    if d.get("verify"):
        p.append(f"<h2>How to confirm it is fixed</h2><p>{_esc(d['verify'])}</p>")
    if d.get("escalate") or d.get("ticket"):
        p.append("<h2>If the fix fails</h2>")
        if d.get("escalate"):
            p.append(f"<p><strong>Escalate to:</strong> {_esc(d['escalate'])}</p>")
        if d.get("ticket"):
            p.append("<p><strong>Ticket text:</strong></p>" + _code(d["ticket"]))
    log = d.get("log", [])[:10]
    if log:
        p.append("<h2>Change history</h2><table><tbody><tr><th>Date</th><th>Edited by</th><th>Change</th></tr>")
        for e in log:
            p.append(f"<tr><td>{_esc(e.get('d', '')[:16].replace('T', ' '))} UTC</td>"
                     f"<td>{_esc(e.get('by') or '-')}</td><td>{_esc(e.get('n', ''))}</td></tr>")
        p.append("</tbody></table>")
    return "".join(p)


def _stamp(data, old_log, note, editor):
    now = datetime.now(timezone.utc).isoformat(timespec="seconds")
    d = dict(data)
    d["updated"] = now
    d["log"] = ([{"d": now, "n": note, "by": editor}] + list(old_log))[:30]
    return d


# ---------- low-level helpers ----------
def _page(page_id):
    r = _req("GET", f"/rest/api/content/{page_id}", params={"expand": "version"})
    if r.status_code == 404:
        raise NotFound()
    r.raise_for_status()
    return r.json()


def _prop(page_id):
    """Returns (data, property_version); (None, 0) if the page has no runbook data."""
    r = _req("GET", f"/rest/api/content/{page_id}/property/{PROP}")
    if r.status_code == 404:
        return None, 0
    r.raise_for_status()
    j = r.json()
    return j["value"], j["version"]["number"]


def _sync_labels(page_id, data):
    """Keep labels in step with category/system. A label failure never fails a save."""
    try:
        want = {"runbook"}
        if _slug(data.get("category")):
            want.add("rb-cat-" + _slug(data["category"]))
        if _slug(data.get("system")):
            want.add("rb-sys-" + _slug(data["system"]))
        r = _req("GET", f"/rest/api/content/{page_id}/label")
        r.raise_for_status()
        have = {x["name"] for x in r.json().get("results", [])}
        for n in have - want:
            if n.startswith(("rb-cat-", "rb-sys-")):
                _req("DELETE", f"/rest/api/content/{page_id}/label/{n}")
        add = [{"prefix": "global", "name": n} for n in want - have]
        if add:
            _req("POST", f"/rest/api/content/{page_id}/label", json=add)
    except requests.RequestException:
        pass


# ---------- public API ----------
def get_runbook(page_id):
    page = _page(page_id)
    data, ver = _prop(page_id)
    if data is None:
        raise NotFound()
    return {"id": page_id, "version": ver, "url": BASE + page["_links"]["webui"], "data": data}


def create_runbook(data, note, editor):
    d = _stamp(data, [], note or "Created", editor)
    payload = {"type": "page", "title": d["title"], "space": {"key": SPACE},
               "ancestors": [{"id": PARENT}],
               "body": {"storage": {"value": render(d), "representation": "storage"}}}
    r = _req("POST", "/rest/api/content", json=payload)
    r.raise_for_status()
    page = r.json()
    pid = page["id"]
    try:
        r = _req("POST", f"/rest/api/content/{pid}/property", json={"key": PROP, "value": d})
        r.raise_for_status()
    except Exception:
        _req("DELETE", f"/rest/api/content/{pid}")     # do not leave a half-made page behind
        raise
    _sync_labels(pid, d)
    return {"id": pid, "version": 1, "url": BASE + page["_links"]["webui"]}


def update_runbook(page_id, data, client_version, note, editor):
    old, ver = _prop(page_id)
    if old is None:
        raise NotFound()
    if ver != client_version:                 # someone saved after this person opened it
        raise Conflict()
    d = _stamp(data, old.get("log", []), note or "Edited", editor)
    r = _req("PUT", f"/rest/api/content/{page_id}/property/{PROP}",
             json={"key": PROP, "value": d, "version": {"number": ver + 1}})
    if r.status_code == 409:
        raise Conflict()
    r.raise_for_status()
    for _ in range(3):                        # page body: retry if the page was edited in Confluence meanwhile
        page = _page(page_id)
        body = {"id": page_id, "type": "page", "title": d["title"],
                "version": {"number": page["version"]["number"] + 1},
                "body": {"storage": {"value": render(d), "representation": "storage"}}}
        r = _req("PUT", f"/rest/api/content/{page_id}", json=body)
        if r.status_code == 409:
            continue
        r.raise_for_status()
        _sync_labels(page_id, d)
        return {"version": ver + 1}
    raise Conflict()


def search_runbooks(q="", category="", limit=40):
    cl = [f"ancestor = {PARENT}", "type = page", 'label = "runbook"']
    if category:
        cl.append(f'label = "rb-cat-{_slug(category)}"')
    for w in re.findall(r"[\w.-]+", q or "")[:6]:       # regex strips quotes, so CQL stays safe
        cl.append(f'text ~ "{w}*"')
    cql = " and ".join(cl) + " order by lastmodified desc"
    r = _req("GET", "/rest/api/content/search", params={"cql": cql, "limit": limit})
    r.raise_for_status()
    pages = r.json().get("results", [])

    def one(p):
        try:
            d, _ = _prop(p["id"])
        except requests.RequestException:
            return None
        if not d:
            return None
        return {"id": p["id"], "title": p["title"], "category": d.get("category", ""),
                "system": d.get("system", ""), "updated": d.get("updated", ""),
                "url": BASE + p["_links"]["webui"]}

    with ThreadPoolExecutor(8) as ex:
        return [x for x in ex.map(one, pages) if x]


ALLOWED = {"image/png": "png", "image/jpeg": "jpg", "image/gif": "gif", "image/webp": "webp"}


def upload_image(page_id, content_type, data):
    ext = ALLOWED.get(content_type)
    if not ext:
        raise ValueError("Only PNG, JPEG, GIF or WebP images are allowed")
    if len(data) > 5_000_000:
        raise ValueError("Image is larger than 5 MB")
    name = f"shot-{uuid.uuid4().hex[:12]}.{ext}"
    r = _req("POST", f"/rest/api/content/{page_id}/child/attachment",
             headers={"X-Atlassian-Token": "no-check"}, files={"file": (name, data, content_type)})
    if r.status_code == 404:
        raise NotFound()
    r.raise_for_status()
    return name


def get_image(page_id, name):
    r = _req("GET", f"/rest/api/content/{page_id}/child/attachment", params={"filename": name})
    if r.status_code == 404:
        raise NotFound()
    r.raise_for_status()
    res = r.json().get("results", [])
    if not res:
        raise NotFound()
    d = _req("GET", res[0]["_links"]["download"], headers={"Accept": "*/*"})
    d.raise_for_status()
    return d.content
