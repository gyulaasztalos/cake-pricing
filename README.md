# cake-pricing

Internal **offer-pricing & catalog webapp** for the one-person pastry business
*Anita Tortái* (a *cukrász manufaktúra* in Szentendre). It replaces a
hand-maintained spreadsheet with a proper app: a grouped offer form, a component
catalog with **temporal pricing**, customer history, box/plate **inventory**, and
an offer **statistics** dashboard.

It is the private, staff-side counterpart to the public
**[cake-order](https://github.com/gyulaasztalos/cake-order)** app, which pushes
verified customer requests here as draft offers via a narrow intake API.

> **Design & requirements** live in a **private** `PLANNING.md` (not in this
> public repo). This README plus [`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md)
> are the public, self-contained documentation. AI assistants: start with
> [`CLAUDE.md`](CLAUDE.md).

## What it does

- **Offers** — build a priced offer by picking components into groups (Alap,
  Piskóta, Töltelék, …); live cost recalc via HTMX; a final ("quoted") price is
  recorded alongside the **calculated** cost so margin is visible. Statuses:
  draft → sent → accepted → deposit → rejected → done. The **slice count** (Szelet)
  comes from the customer request or the chef, shows as "12 szeletes" in the list
  and calendar, and with a final price yields a Ft/slice note. Recording a
  **Lemondás** marks an order the customer accepted and then cancelled — it stays
  in the win rate, drops off the calendar, and contributes only whatever deposit
  you actually kept (remove its payment lines if you refunded it).
  Payments go in the **Fizetés** block — one line per instalment, each with a
  method (Utalás, Készpénz or Revolut) and a whole-forint amount, so a transfer
  deposit and the rest in cash are two lines. **Fizetve** is their sum (read-only)
  and auto-sets the status: below the final price → Előlegezve (deposit), at/above →
  Kész (done); it is shown in red wherever it falls short of the final price. A **Nyereség %** field sits beside the final
  price and the two are bound — edit either and the other follows (the % is
  derived from the price, never stored). Components in the **Extra** group
  (candle, sparkler asked for at handover) are the exception: adding one raises
  the final price instead of eating the margin. An ⚓ marks whichever of the two
  is currently held fixed. The list filters by multi-select status
  (defaulting to the active ones — everything but rejected/done) and multi-select
  year (defaulting to the current year; none ticked = all years; the year narrows
  finished offers only, an open one always shows), and is
  ordered by **deadline, nearest first**; a toggle flips it to latest-first (handy
  once the status filter is cleared). Undated offers always sort last.
  Offer lines flag their price confidence: an amber **$** when no price window
  covered the offer's pricing date (the earliest known price was used) and a red
  **⚠** when the component has no price at all, so the line is a bare 0 Ft.
- **Címke & Gyártmánylap** — two buttons under the offer form open a **PDF in a
  new tab**: a sticker (size set on Beállítások; the font shrinks until it fits one
  label) and an A4 production sheet (one ingredient column per group). Both leave
  out the **Extra** group (candles, sparklers) and list
  only **Alapanyag** (ingredient) components, in **descending amount** (g and ml
  compare equally; a `db` line counts as 1 g however many pieces). For an
  ingredient used in two groups (sugar in sponge and filling), make one component
  per group that prints the same (same name or same Megjelenítési név): the sheet
  shows both columns, the label lists it once. Same-named products with different
  Összetevői (two mascarpone brands) stay separate on the label, each with its list. A component can
  get a **Megjelenítési név** printed instead of its name, exactly as typed
  (Nutella stays capitalised; a plain name is printed in lower case) and carry its
  own **Összetevői** list (printed in parentheses), typed as plain text. The app
  prints the **allergens** bold + underlined by itself, in names and lists alike
  ("**tej**" in "tejsavópor"). The component form previews the result and warns when
  a word hides its source ("lecitinek", "liszt"). Lecithin is always marked, unless
  it is from sunflower or rapeseed (napraforgó, repce). For an allergen the app does not
  know, tick **Allergén** (the name) or write `==szó==` (in the list). The text of both documents is a sandboxed
  **Jinja template** edited on Beállítások (`{{ ingredient_list }}`,
  `{{ ingredient_table }}`, `{{ portions }}`, `{% if portions %}torta{% else
  %}desszert{% endif %}`, …). The PDF reflects the form as it is on screen, unsaved
  edits included.
- **Components & temporal prices** — each component (ingredient / service /
  stock_item) has an append-only price history with non-overlapping validity
  windows. An offer is always priced with the price **effective on its pricing
  date**, so re-opening an old offer never re-prices it.
- **Recipes** (`/recipes`) — reusable line sets to seed a new offer quickly.
  "Save as recipe" from an offer excludes the Alap (base-cost) group. Any offer
  can also be **copied** into a new draft (its lines, flavor, and slice count; the
  customer, theme, deadline, and notes reset).
- **Customers** — history and notes; a customer can be anonymized (never deleted),
  which keeps their offers in the statistics.
- **Inventory** — a stock-movement ledger; stock-item lines on an offer consume
  stock automatically — a rejected or cancelled offer gives it back;
  deliveries/corrections adjust it. Warning-only at zero.
  Each line shows its **stock value** (on-hand × current unit price, 0 when the
  balance is zero or negative), with a total under the list.
- **Statistics** (`/stats`) — **Bevétel** is money actually received (every
  payment, deposits included; never a quote), split by **Fizetési mód**. Beside it,
  **Tervezett bevétel** (what ongoing orders have still to pay) and **Hiány** (what
  finished orders never paid) — neither counts as revenue. **Kész munkák bontása**
  (each Alap component, anyagköltség, Üzleti profit, borravaló, less Hiány, plus
  deposits on ongoing orders and cancellation fees) reconciles exactly to Bevétel.
  Figures are filed by each order's **Határidő** (deadline), or by its creation
  date while it has none. Pick a year to get a month selector too: a month
  narrows every figure except the two charts, which always show the whole year
  month by month. Winning an offer is not the same as being paid for
  it, so the win rate still counts every won offer. Plus KPIs (win rate, revenue, average offer,
  new customers), offers by
  slice count with the average Ft/slice per size, and server-rendered SVG charts;
  all-time (yearly) or a single year (monthly). Aggregate-only, so anonymized
  customers are respected.
- **Calendar** (`/schedule`) — a month view of offer deadlines (rejected excluded),
  click a day to start a new offer for it. A published, tokenized `.ics` feed
  lets the chef subscribe in Apple Calendar (subscription URL on Beállítások).
- **Automatic price update** — a daily CronJob downloads the *árfigyelő* price
  file and updates the base price of any component tagged with a *Termék
  azonosító*; e-mails a change report, badges each tagged component in the UI as
  in-sync (Ⓐ) or not-found (⚠), and
  exposes a last-success gauge on `/metrics` for staleness alerting.
- **Intake API** (`/api/intake/offers`) — the single token-authed write path used
  by cake-order to create an external draft offer. It also has a port of its own
  (`:8001`), so cake-order can reach nothing else.
- **Portability** — full JSON export/import of the database (settings page). An
  import replaces everything, so it asks first and refuses an incomplete file.

Amounts and prices accept Hungarian notation (`2,5`, `45 000`, `45.000`) in any browser locale; search and sorting know the accented letters; edit forms return to the page you came from on Save/Cancel.

## Stack

FastAPI · SQLAlchemy 2.0 · Alembic · Jinja + HTMX · Pico.css · PostgreSQL ·
Python 3.14. Packaged with **uv**, built as a multi-arch (amd64 + arm64) Docker
image, deployed to a k3s HomeLab via **ArgoCD** GitOps, and reached internally
behind **Authentik** forward-auth (no public exposure).

## Local development

Requires [uv](https://docs.astral.sh/uv/) and PostgreSQL (the DB is central here —
temporal pricing uses SQL views and a GiST exclusion constraint).

```bash
uv sync                                   # create .venv from uv.lock

podman run -d --name cakepricingpg -e POSTGRES_PASSWORD=devpass -e POSTGRES_USER=cake \
  -e POSTGRES_DB=cake-pricing -e POSTGRES_INITDB_ARGS="--locale=C --encoding=UTF8" \
  -p 55434:5432 postgres:19   # C locale, like production (accents!)
export DATABASE_URL="postgresql+psycopg://cake:devpass@localhost:55434/cake-pricing"
uv run alembic upgrade head

uv run uvicorn app.main:app --reload      # http://localhost:8000 (redirects to /offers)

# quality gates (what CI runs)
uv run ruff check . && uv run ruff format --check .
uv run mypy
uv run pytest                             # a single test: uv run pytest tests/test_stats.py -q
```

Browser (Playwright) tests need Chromium: `uv run playwright install --with-deps
chromium`. They are deselected with `-k "not browser"`.

> If `uv run` is flaky under a pyenv shell, call venv binaries directly
> (`.venv/bin/python -m pytest`). If mypy's incremental cache hits a disk error,
> run `mypy --no-incremental --cache-dir=/dev/null`.

If you change dependencies in `pyproject.toml`, regenerate and commit the lock:
`uv lock`.

## Docker

```bash
docker build -t cake-pricing:dev .
docker run --rm -p 8000:8000 cake-pricing:dev   # :8001 = the intake API only
```

## Releases (CI/CD)

Every push/PR runs the workflow: `ruff check` + `ruff format --check`, `mypy`,
`alembic upgrade head` against a Postgres service, `pytest` (incl. Playwright
Chromium), `bandit`, `pip-audit`.

Releases are automatic. When a merged pull request changes anything that goes
into the image (application code, migrations, `Dockerfile`, dependencies), the
**Auto release** workflow:

1. waits for CI to pass on the merge commit,
2. bumps the patch version in `pyproject.toml`, `app/__init__.py` and `uv.lock`,
3. tags `vX.Y.Z` and publishes a GitHub release listing the commits since the
   previous release,
4. builds and pushes the multi-arch image to Docker Hub
   (`asztalosgyula/cake-pricing`) and GHCR.

Renovate in homelab-charts and the ArgoCD repo then bumps the deployed image tag →
ArgoCD syncs it. The image carries OCI labels (`org.opencontainers.image.source`,
`.version`, `.revision`, and `.url` pointing at its release page), so those Renovate
PRs include the release notes. Merges that only touch tests, docs or CI don't release. For a
minor or major release, set the version by hand in the pull request; the workflow
releases that version instead of bumping the patch.

## Route map

UI (HTML, HTMX partials): `/offers`, `/schedule`, `/customers`, `/components`,
`/recipes`, `/inventory`, `/groups`, `/stats`, `/settings` (export/import, document
templates). PDFs: `POST /offers/label.pdf`, `POST /offers/production-sheet.pdf`
(submitted by the offer form).
Ops: `/healthz`, `/readyz`, `/metrics`. Machine (tokenized, Authentik-skipped):
`GET /calendar/{token}/offers.ics`. API: `POST /api/intake/offers` (bearer token).

The daily price-sync CronJob runs `python -m app.jobs.price_sync` (not an HTTP
route) — see [`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md).

## Configuration

Env-driven ([`app/config.py`](app/config.py)): `APP_LOCALE`,
`MASS_VOLUME_STEP`, `DEFAULT_PROFIT_PCT`, `INTAKE_TOKEN` (empty disables the
intake API), `CALENDAR_TOKEN` (empty disables the `.ics` feed → 404), `RECEIPTS_TOKEN` (empty disables the
SPAR / Auchan receipt Shortcut API → 503), the
`SMTP_*` group + `MAIL_FROM`/`ORDER_INBOX` (price-report e-mail), and
`PRICE_SYNC_URL`. `DATABASE_URL` is required.

## Where to read next

- [`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md) — the pricing model, data model,
  offer lifecycle, intake, inventory, and deployment.
- [`docs/spar-parancs.md`](docs/spar-parancs.md) — setting up the iPhone Shortcut
  that sends MySPAR (and Auchan) receipts straight in (Hungarian, for the chef).
- [`CLAUDE.md`](CLAUDE.md) — orientation for AI assistants.
- [`schema.sql`](schema.sql) — annotated DDL mirror of the ORM + the cost views.

## License

© 2026 Gyula Asztalos. Licensed under the **GNU Affero General Public License v3.0**
(AGPL-3.0) — see [`LICENSE`](LICENSE). Because this is a network application, the AGPL's
§13 applies: if you run a modified version as a service, you must offer its users the
corresponding source. The source is at <https://github.com/gyulaasztalos/cake-pricing>.
