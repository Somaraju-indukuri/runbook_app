"""Tiny in-memory stand-in for the Confluence REST API, only the calls the Runbook app uses.
Run:  uvicorn tests.fake_confluence:app --port 8099
"""
import itertools
import json
import re

from fastapi import FastAPI, Request, Response

app = FastAPI()
PAGES, PROPS, LABELS, ATT = {}, {}, {}, {}
_ids = itertools.count(1000)
P = "/wiki/rest/api"


def J(obj, code=200):
    return Response(json.dumps(obj), code, media_type="application/json")


def view(p):
    return {"id": p["id"], "title": p["title"], "type": "page", "version": {"number": p["v"]},
            "_links": {"webui": f"/spaces/T/pages/{p['id']}"}}


@app.post(P + "/content")
async def create(req: Request):
    j = await req.json()
    if any(p["title"] == j["title"] for p in PAGES.values()):
        return J({"message": "A page with this title already exists in this space"}, 400)
    pid = str(next(_ids))
    PAGES[pid] = {"id": pid, "title": j["title"], "v": 1, "body": j["body"]["storage"]["value"]}
    LABELS[pid] = set()
    return J(view(PAGES[pid]))


@app.get(P + "/content/search")
def search(cql: str, limit: int = 25):
    labels = re.findall(r'label = "([^"]+)"', cql)
    words = [w.lower() for w in re.findall(r'text ~ "([^"*]+)\*"', cql)]
    out = []
    for p in PAGES.values():
        if not all(l in LABELS[p["id"]] for l in labels):
            continue
        text = (p["title"] + " " + p["body"]).lower()
        if all(w in text for w in words):
            out.append(view(p))
    return J({"results": out[:limit]})


@app.get(P + "/content/{pid}")
def get_page(pid: str):
    return J(view(PAGES[pid])) if pid in PAGES else J({}, 404)


@app.put(P + "/content/{pid}")
async def put_page(pid: str, req: Request):
    j = await req.json()
    p = PAGES[pid]
    if j["version"]["number"] != p["v"] + 1:
        return J({"message": "version conflict"}, 409)
    p.update(title=j["title"], v=p["v"] + 1, body=j["body"]["storage"]["value"])
    return J(view(p))


@app.delete(P + "/content/{pid}")
def del_page(pid: str):
    PAGES.pop(pid, None)
    return Response(status_code=204)


@app.get(P + "/content/{pid}/property/{key}")
def get_prop(pid: str, key: str):
    v = PROPS.get((pid, key))
    return J({"key": key, "value": v[0], "version": {"number": v[1]}}) if v else J({}, 404)


@app.post(P + "/content/{pid}/property")
async def post_prop(pid: str, req: Request):
    j = await req.json()
    PROPS[(pid, j["key"])] = (j["value"], 1)
    return J({"key": j["key"]})


@app.put(P + "/content/{pid}/property/{key}")
async def put_prop(pid: str, key: str, req: Request):
    j = await req.json()
    cur = PROPS[(pid, key)][1]
    if j["version"]["number"] != cur + 1:
        return J({"message": "version conflict"}, 409)
    PROPS[(pid, key)] = (j["value"], cur + 1)
    return J({"key": key})


@app.get(P + "/content/{pid}/label")
def get_labels(pid: str):
    return J({"results": [{"name": n} for n in sorted(LABELS[pid])]})


@app.post(P + "/content/{pid}/label")
async def add_labels(pid: str, req: Request):
    for l in await req.json():
        LABELS[pid].add(l["name"])
    return J({})


@app.delete(P + "/content/{pid}/label/{name}")
def del_label(pid: str, name: str):
    LABELS[pid].discard(name)
    return Response(status_code=204)


@app.post(P + "/content/{pid}/child/attachment")
async def add_att(pid: str, req: Request):
    if pid not in PAGES:
        return J({}, 404)
    raw = await req.body()
    name = re.search(rb'filename="([^"]+)"', raw).group(1).decode()
    ATT[(pid, name)] = raw.split(b"\r\n\r\n", 1)[1].rsplit(b"\r\n--", 1)[0]
    return J({"results": [{"title": name}]})


@app.get(P + "/content/{pid}/child/attachment")
def list_att(pid: str, filename: str = ""):
    res = [{"title": n, "_links": {"download": f"/download/attachments/{pid}/{n}"}}
           for (i, n) in ATT if i == pid and n == filename]
    return J({"results": res})


@app.get("/wiki/download/attachments/{pid}/{name}")
def download(pid: str, name: str):
    return Response(ATT[(pid, name)], media_type="application/octet-stream")
