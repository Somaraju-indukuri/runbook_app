# Runbook App

Create and edit runbooks in a standard format. **Save writes straight to Confluence** (no copy and paste).
Confluence is the only storage, same idea as the handover app.

## How it works
- One Confluence page per runbook, under a parent page called "Runbooks".
- The structured data (steps, commands, ticket text, change history) is stored as JSON in a page
  content property named `runbook`. The page body is regenerated from it on every save, so every
  runbook looks identical. Edit through the app, manual edits in Confluence get overwritten.
- Screenshots are uploaded as Confluence attachments to the same page.
- Labels `runbook`, `rb-cat-<category>`, `rb-sys-<system>` are kept in sync for search.
- Two people editing at once: the second save gets a 409 and is asked to reload (nothing is overwritten).

## Setup (Codespaces)
1. In Confluence, create a parent page called **Runbooks** and note its page ID (the number in the page URL).
2. Codespaces secrets (never commit these). `CONF_URL`, `CONF_EMAIL` and `CONF_TOKEN` can be the same ones the handover app uses: GitHub > Settings > Codespaces > open the secret > Repository access > add this repo. `CONF_RUNBOOK_SPACE` and `CONF_RUNBOOK_PARENT_ID` are new secrets:

| Name | Value |
|---|---|
| `CONF_URL` | Base URL only. Cloud: `https://name.atlassian.net/wiki`. Data Center: no `/wiki` |
| `CONF_EMAIL` | Your Atlassian email (Cloud only) |
| `CONF_TOKEN` | Cloud: API token. Data Center: Personal Access Token |
| `CONF_RUNBOOK_SPACE` | Space key of the Runbooks space. Different name from the handover app's `CONF_SPACE` on purpose |
| `CONF_RUNBOOK_PARENT_ID` | Page ID of the "Runbooks" parent page. Different name from the handover app's `CONF_PARENT_ID` on purpose, so the two apps never share a parent |
| `CONF_AUTH_MODE` | `cloud` (default) or `datacenter` |

3. Restart the Codespace so secrets load, then from the repo root:
```
pip install -r requirements.txt
uvicorn app.main:app --host 0.0.0.0 --port 8000 --reload
```

## Test without Confluence
```
pip install httpx
python -m tests.smoke
```
This runs the whole flow (create, edit, conflict, screenshots, search, secret blocking) against a small
fake Confluence in `tests/fake_confluence.py`.

## Switching to the company Confluence
Only the auth block at the top of `app/confluence.py` differs. For Data Center set
`CONF_AUTH_MODE=datacenter`, `CONF_URL` without `/wiki`, and `CONF_TOKEN` to the PAT.

## Known limits (v1)
- No login yet. Anyone who can reach the app can edit. "Your name" in the save bar is typed by the
  person, so it is not verified. All Confluence edits appear under the token's account.
- Removed screenshots stay as attachments on the page.
- New pages can take a few seconds to appear in search.
- If the page body write fails after the data write, the next save fixes the body.
- Not built yet: retention, offline HTML export, SSO.
