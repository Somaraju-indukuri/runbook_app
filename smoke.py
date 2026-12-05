"""End-to-end check of the Runbook app against the fake Confluence (no real Confluence needed).
Run from the repo root:  python -m tests.smoke
"""
import os
import threading
import time

import uvicorn

os.environ.update(CONF_URL="http://127.0.0.1:8099/wiki", CONF_EMAIL="a@b.c", CONF_TOKEN="x",
                  CONF_RUNBOOK_SPACE="T", CONF_RUNBOOK_PARENT_ID="1")

from tests import fake_confluence as fake            # noqa: E402

threading.Thread(target=lambda: uvicorn.run(fake.app, port=8099, log_level="error"), daemon=True).start()
time.sleep(1.2)

from fastapi.testclient import TestClient            # noqa: E402
from app.main import app                             # noqa: E402

c = TestClient(app)
ok = lambda name, cond: print(("PASS " if cond else "FAIL ") + name) or (cond or exit(1))

rb = {"title": "Password reset fails", "category": "Entra", "system": "Corp AD",
      "symptom": "Self-service reset errors", "verify": "User signs in",
      "escalate": "AD team", "ticket": "Reset failed for <userid>",
      "steps": [{"text": "Check status", "cmd": "Get-ADUser -Identity <userid>", "imgs": []}]}

ok("index page served", c.get("/").status_code == 200)
r = c.post("/api/runbooks", json={"data": rb, "note": "", "editor": "Nani"}); ok("create", r.status_code == 200)
pid = r.json()["id"]
g = c.get(f"/api/runbooks/{pid}").json()
ok("load back, version 1, log has Created", g["version"] == 1 and g["data"]["log"][0]["n"] == "Created")
body = fake.PAGES[pid]["body"]
ok("page body has code macro + change history", "ac:structured-macro" in body and "Change history" in body)
ok("labels set", {"runbook", "rb-cat-entra", "rb-sys-corp-ad"} <= fake.LABELS[pid])

rb["steps"].append({"text": "Reset password", "cmd": "", "imgs": []}); rb["category"] = "Identity"
r = c.put(f"/api/runbooks/{pid}", json={"data": rb, "version": 1, "note": "added step 2", "editor": "Nani"})
ok("update with right version", r.status_code == 200 and r.json()["version"] == 2)
ok("labels re-synced on category change", "rb-cat-identity" in fake.LABELS[pid] and "rb-cat-entra" not in fake.LABELS[pid])
r = c.put(f"/api/runbooks/{pid}", json={"data": rb, "version": 1, "note": "stale", "editor": "X"})
ok("stale version rejected with 409", r.status_code == 409)

png = b"\x89PNG\r\n\x1a\n" + b"0" * 50
r = c.post(f"/api/runbooks/{pid}/attachments", content=png, headers={"content-type": "image/png"}); ok("upload image", r.status_code == 200)
name = r.json()["name"]
ok("download image via proxy", c.get(f"/api/runbooks/{pid}/image/{name}").content == png)
ok("bad image type rejected", c.post(f"/api/runbooks/{pid}/attachments", content=b"x", headers={"content-type": "text/html"}).status_code == 422)
rb["steps"][0]["imgs"] = [name]
r = c.put(f"/api/runbooks/{pid}", json={"data": rb, "version": 2, "note": "shot", "editor": "Nani"})
ok("save with screenshot", r.status_code == 200 and "ri:attachment" in fake.PAGES[pid]["body"])

ok("search by keyword", [x["id"] for x in c.get("/api/runbooks?q=password").json()] == [pid])
ok("search miss", c.get("/api/runbooks?q=zzzz").json() == [])
ok("category filter", len(c.get("/api/runbooks?category=Identity").json()) == 1)

bad = dict(rb, ticket="password: Hunter2!")
ok("secret blocked", c.post("/api/runbooks", json={"data": bad}).status_code == 422)
ok("duplicate title -> friendly 400", c.post("/api/runbooks", json={"data": rb}).status_code == 400)
ok("bad page id rejected", c.get("/api/runbooks/abc").status_code == 422)
ok("missing page -> 404", c.get("/api/runbooks/999999").status_code == 404)
print("ALL GOOD")
