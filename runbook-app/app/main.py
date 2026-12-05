import re
from pathlib import Path

import requests
from fastapi import APIRouter, FastAPI, HTTPException, Request, Response
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field, field_validator, model_validator

from app import confluence as cf

app = FastAPI(title="Runbook App")
api = APIRouter(prefix="/api")
STATIC = Path(__file__).parent / "static"

IMG_RE = re.compile(r"^shot-[a-z0-9]{12}\.(png|jpg|gif|webp)$")
PAGE_RE = re.compile(r"^\d{1,20}$")
EXT_TYPE = {"png": "image/png", "jpg": "image/jpeg", "gif": "image/gif", "webp": "image/webp"}
SECRETS = [
    (re.compile(r"password\s*[:=]\s*[^\s<]+", re.I), 'a "password: value" line'),
    (re.compile(r"\b(secret|token|api[_-]?key)\s*[:=]\s*[^\s<]+", re.I), "a secret or token value"),
    (re.compile(r"\bAKIA[0-9A-Z]{16}\b"), "an AWS access key"),
    (re.compile(r"Bearer\s+[A-Za-z0-9._-]{20,}"), "a bearer token"),
]


class Step(BaseModel):
    text: str = Field("", max_length=2000)
    cmd: str = Field("", max_length=4000)
    imgs: list[str] = Field(default_factory=list, max_length=10)

    @field_validator("imgs")
    @classmethod
    def check_imgs(cls, v):
        for n in v:
            if not IMG_RE.match(n):
                raise ValueError("Invalid screenshot name")
        return v


class Runbook(BaseModel):
    title: str = Field(max_length=150)
    category: str = Field(max_length=60)
    system: str = Field("", max_length=100)
    symptom: str = Field("", max_length=1000)
    steps: list[Step] = Field(max_length=60)
    verify: str = Field("", max_length=1000)
    escalate: str = Field("", max_length=300)
    ticket: str = Field("", max_length=3000)

    @field_validator("title", "category")
    @classmethod
    def required(cls, v):
        v = v.strip()
        if not v:
            raise ValueError("This field is required")
        return v

    @model_validator(mode="after")
    def check(self):
        if not any(s.text.strip() or s.cmd.strip() or s.imgs for s in self.steps):
            raise ValueError("Add at least one step")
        blob = "\n".join([self.title, self.symptom, self.verify, self.escalate, self.ticket] +
                         [s.text + "\n" + s.cmd for s in self.steps])
        found = [label for rx, label in SECRETS if rx.search(blob)]
        if found:
            raise ValueError("This looks like it contains " + ", ".join(found) +
                             ". Replace it with a <placeholder> before saving.")
        return self


class SaveIn(BaseModel):
    data: Runbook
    version: int | None = None
    note: str = Field("", max_length=200)
    editor: str = Field("", max_length=60)


def _msg(resp):
    try:
        return str(resp.json().get("message", ""))[:200] or resp.text[:200]
    except ValueError:
        return resp.text[:200]


def run(fn, *a, **k):
    try:
        return fn(*a, **k)
    except cf.NotFound:
        raise HTTPException(404, "Runbook not found")
    except cf.Conflict:
        raise HTTPException(409, "Someone else saved this runbook while you were editing. "
                                 "Reload it and apply your change again.")
    except ValueError as e:
        raise HTTPException(422, str(e))
    except requests.HTTPError as e:
        code = e.response.status_code
        if code in (401, 403):
            raise HTTPException(502, "Confluence rejected the login or permissions (check the token and space access)")
        if code == 400:
            raise HTTPException(400, "Confluence rejected the page: " + _msg(e.response))
        raise HTTPException(502, f"Confluence error ({code})")
    except requests.RequestException:
        raise HTTPException(502, "Could not reach Confluence")


def _pid(page_id):
    if not PAGE_RE.match(page_id):
        raise HTTPException(422, "Bad page id")
    return page_id


@app.get("/", include_in_schema=False)
def index():
    return FileResponse(STATIC / "index.html")


@api.get("/runbooks")
def search(q: str = "", category: str = ""):
    return run(cf.search_runbooks, q, category)


@api.get("/runbooks/{page_id}")
def read(page_id: str):
    return run(cf.get_runbook, _pid(page_id))


@api.post("/runbooks")
def create(body: SaveIn):
    return run(cf.create_runbook, body.data.model_dump(), body.note.strip(), body.editor.strip())


@api.put("/runbooks/{page_id}")
def update(page_id: str, body: SaveIn):
    if body.version is None:
        raise HTTPException(422, "Missing version")
    return run(cf.update_runbook, _pid(page_id), body.data.model_dump(), body.version,
               body.note.strip(), body.editor.strip())


@api.post("/runbooks/{page_id}/attachments")
async def upload(page_id: str, request: Request):
    pid = _pid(page_id)
    ctype = request.headers.get("content-type", "").split(";")[0].strip()
    data = await request.body()
    name = await run_in_threadpool(run, cf.upload_image, pid, ctype, data)
    return {"name": name}


@api.get("/runbooks/{page_id}/image/{name}")
def image(page_id: str, name: str):
    if not IMG_RE.match(name):
        raise HTTPException(422, "Bad image name")
    data = run(cf.get_image, _pid(page_id), name)
    return Response(data, media_type=EXT_TYPE[name.rsplit(".", 1)[1]],
                    headers={"Cache-Control": "private, max-age=3600"})


app.include_router(api)
