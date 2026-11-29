# Ticket P1 — Demo-sharing hardening

**Status:** planned → implementing
**Scope:** deliberately narrow. Two small, independent pieces: an
optional read-only mode for the favourites write endpoints (`api/`), and
two demo-framing fixes in the hosted prototype UI.
**Non-goals:** zero `core/` changes; no change to any existing default
behaviour; not multi-tenant auth (that stays ticket 1.4's job — see
`CLAUDE.md`'s standing shared-credential debt entry).

## Motivation

The public demo VM (`api.stingraymarinetechnology.com`, cloud role) is
shared with prospects. Two gaps:

1. `POST`/`DELETE /v1/favourites` are this API's only state-writing
   endpoints and they sit behind the one shared Basic Auth credential
   that is *embedded in the hosted demo page's own JavaScript*
   (`prototype/stingray_planner.html`'s `API_AUTH`). Anyone viewing the
   demo can therefore write to, and delete from, the demo's favourites
   store. Nothing valuable is at risk (a demo vessel's saved pins), but
   it is unnecessary mutable surface on a public box.
2. The demo currently reads as a finished product for *this* vessel. It
   needs a persistent, honest one-line frame: reference hull, real
   forecasts/tides/geography, per-hull fitting at install.

## Part 1 — `api/`: optional read-only favourites

### 1a. `Settings.favourites_read_only: bool = False`

New field in `api/config.py`, env `STINGRAY_FAVOURITES_READ_ONLY`.

**Deliberately a standalone config flag, not derived from
`STINGRAY_ROLE=cloud`.** The cloud role is a *deployment-target* flag
(what data path and network posture the process uses), not a
*trust-posture* flag — a future cloud deployment serving a real paying
tenant will want favourites writes enabled. Tying the two would make
that deployment impossible without a code change. The public demo VM
sets the flag explicitly in its own `.env`.

**Parsing:** there is currently *no* bool setting in `Settings` at all
(checked: only `_env_float`/`_env_int`/`_env_origins` exist), so "parsed
like existing bool settings" becomes: a new `_env_bool` helper in the
same shape as its three siblings — `None` → the declared default,
otherwise a documented truthy/falsey token set
(`1/true/yes/on` / `0/false/no/off`, case-insensitive), and a
`ValueError` on anything else.

Fail-fast on an unrecognised value, rather than defaulting to `False`,
matches `STINGRAY_ROLE`'s own existing validation precedent in the same
function — and here the silent-`False` direction is the *unsafe* one: a
typo (`STINGRAY_FAVOURITES_READ_ONLY=tru`) would silently leave the
public demo writable with no signal anywhere.

### 1b. The 403

A `FavouritesReadOnlyError` exception + a handler, following
`api/jobs.py`'s `QueueFullError` → `api/errors.py`'s
`queue_full_handler` precedent exactly, rather than returning a
`JSONResponse` inline from the route:

- the exception class lives in `api/favourites.py` (its own domain
  module, as `QueueFullError` lives in `api/jobs.py`);
- the handler lives in `api/errors.py`, registered in `api/main.py`
  alongside the other two;
- this is what gets the **standard error shape**
  (`{"code": ..., "message": ...}`). A bare `HTTPException` would
  produce FastAPI's `{"detail": ...}` instead, which the demo client's
  `apiFetch` does not read.

`code = "favourites_read_only"`, message explaining saving is disabled
on the public demo.

Both write routes (`create_favourite`, `delete_favourite` in
`api/routes.py` — the handlers for the endpoints, the store functions in
`api/favourites.py` stay untouched and stay usable) call one shared
`_require_favourites_writable(app_state)` guard as their first
statement, *before* any pack-id resolution or DB work: under the flag a
write must not touch the store at all, and must not be able to leak
whether a given favourite id exists (the `DELETE` 404 path).

`GET /v1/favourites` is unaffected — the demo's own favourites dropdown
keeps working, and the guard is only ever called from the two write
handlers.

### 1c. Tests (`tests/test_api_favourites.py`)

A second `client` fixture with the flag set, plus:

- `POST` returns 403 with `code == "favourites_read_only"`;
- `DELETE` returns 403 with the same code (on a favourite that genuinely
  exists, seeded through the store directly rather than through the
  now-blocked `POST`, so the test proves the guard fires ahead of the
  real delete rather than riding on a 404);
- `GET` still 200s under the flag;
- `_env_bool` round-trip + the unrecognised-value `ValueError`.

Writes-work-when-unset is **not** duplicated — every existing test in
this file already runs against the default (`False`) fixture and would
fail if the guard misfired.

### 1d. Docs

- `deploy/.env.example`: the new var, commented out (default `false`),
  with the "set this on the public demo, deliberately not tied to
  `STINGRAY_ROLE`" rationale.
- `deploy/README.md` Cloud VM runbook §6 ("Configure `.env`"): a short
  paragraph — add `STINGRAY_FAVOURITES_READ_ONLY=true` for the public
  demo deployment; leave it unset for a real tenant.

## Part 2 — `prototype/stingray_planner.html`

### 2a. Graceful 403 handling

`apiFetch` currently has no `403` branch, so a 403 falls through to the
catch-all `if(!resp.ok)` and is thrown as
`ApiError("network", "…unexpected error (403)")` — exactly the
misclassification `CLAUDE.md`'s B2 error-classification gotcha warns
about (a server policy answer painted as a connectivity failure).

Fix, at the `apiFetch` layer so it covers any future write path too:
a `403` branch reads the standard error body and throws
`ApiError("favourites_read_only", message)` when `code` matches, and a
generic `ApiError("forbidden", …)` otherwise. Classification stays in
one place; call sites just read `e.kind`.

`saveFav`'s existing `catch` then special-cases that kind into a small
non-blocking notice — "Saving favourites is disabled on the public
demo" — using the existing `chatPush("ai", …)` advisory channel it
already uses for its success and failure lines, **not** `showError`'s
header banner (which is reserved for connectivity/auth/job failures and
is deliberately alarming).

Note: this prototype has **no** favourites-delete UI (confirmed by
grep — only `GET` and `POST` are called). The `apiFetch`-level branch
covers `DELETE` the moment one is added; nothing further to wire today.
`loadFavourites`'s `GET` path is unaffected either way.

### 2b. Persistent framing note

One line, in the **footer** rather than beside the region selector: the
region selector shares a flex row with the map card's `h2` and the "Fit
region" button directly above the canvas, and anything added there
either crowds that row or sits between the row and the chart — which the
brief rules out. The footer is the other option the brief names, is
persistent, and carries zero crowding risk.

Text: *Demonstrator — reference 50 m vessel · live forecasts, tides &
real chart geography · vessel models are fitted per-hull during
install*, on its own line above the existing boilerplate, reusing the
footer's own type/colour with the lead word in the brand accent so it
reads as framing rather than as more small print.

## Verification

- `pytest` (fast suite) and `ruff check`/`ruff format --check` green.
- The two new 403 tests confirmed to actually fail against the
  pre-change routes (this project's standing "confirm a regression test
  actually regresses" discipline).
- Prototype: JS is not covered by `pytest`; the 403 path is verified by
  reading the real response body shape the new API tests assert on, so
  client and server agree on `code`/`message` by construction.

## Deploy steps

Commits are left to Jack per the brief. Both halves are independent —
either can go first, and the demo tolerates both orders (the old page
against the new API shows "Couldn't save favourite — Planning service
returned an unexpected error (403)" rather than the friendly notice; the
new page against the old API never sees a 403 at all).

**Core repo → the cloud VM** (no rebuild needed: the flag is read from
`.env` at startup, and no binary code path changed that the VM's current
binary doesn't already have... *unless* the VM is running a pre-P1
binary, which it is — so this does need a rebuild, see below):

1. Commit + push the core repo (`api/`, `tests/`, `deploy/`, `docs/`,
   `ROADMAP.md`, `CLAUDE.md`).
2. On the VM, follow `deploy/README.md`'s existing **Upgrading**
   subsection — `git pull` in the checkout → rebuild the binary →
   `sudo deploy/linux/install.sh` (which now atomic-replaces the busy
   binary, restarts the unit if it was already active, and runs its own
   post-install health check).
3. Edit `/opt/stingray/.env` and add:
   `STINGRAY_FAVOURITES_READ_ONLY=true`
4. `sudo systemctl restart stingray-planner`
   (`install.sh` already restarts, but step 3 happens after it.)
5. Verify — writes blocked, reads fine:
   ```
   curl -s -o /dev/null -w '%{http_code}\n' -u <user>:<pass> \
     -X POST -H 'Content-Type: application/json' \
     -d '{"name":"x","lat_deg":43.55,"lon_deg":7.17,"pack_id":"med_full"}' \
     https://api.stingraymarinetechnology.com/v1/favourites?vessel_id=demo
   # expect 403
   curl -s -u <user>:<pass> \
     'https://api.stingraymarinetechnology.com/v1/favourites?vessel_id=demo'
   # expect 200 + the existing list
   ```

**Demo repo → GitHub Pages:** commit + push
`prototype/stingray_planner.html` in its own repo
(`github.com/Trigger-nav/stingray-demo`, the separate checkout under
`prototype/` — it is gitignored by the core repo). GitHub Pages
redeploys on push; hard-reload the demo, confirm the footer framing line
is present and that clicking **★ Save origin** on a custom endpoint
shows the chat notice rather than the red header banner.
