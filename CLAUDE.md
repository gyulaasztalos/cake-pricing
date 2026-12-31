# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## What this is

Internal, staff-only **cake offer-pricing + catalog + inventory + stats** web app
(FastAPI + SQLAlchemy + Jinja/HTMX + Pico.css, Python 3.14+, `uv`; the image and
CI run the version in the `Dockerfile`). Sibling of the public **cake-order**
app; deployed to a k3s HomeLab via the **ArgoCD** repo, reached behind
**Authentik** forward-auth (not public). Full detail:
[`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md); overview: [`README.md`](README.md);
annotated DDL: [`schema.sql`](schema.sql). Spec lives in a **private**
`PLANNING.md` (the `§` refs) — not in this repo.

## Commands

```bash
uv sync
# DB is required for most of the app and its tests:
podman run -d --name cakepricingpg -e POSTGRES_PASSWORD=devpass -e POSTGRES_USER=cake \
  -e POSTGRES_DB=cake-pricing -e POSTGRES_INITDB_ARGS="--locale=C --encoding=UTF8" \
  -p 55434:5432 postgres:19   # C locale, like production (accents!)
export DATABASE_URL="postgresql+psycopg://cake:devpass@localhost:55434/cake-pricing"
uv run alembic upgrade head

uv run uvicorn app.main:app --reload      # :8000 → /offers
uv run ruff check . && uv run ruff format --check .
uv run mypy
uv run pytest                             # single: uv run pytest tests/test_stats.py -q
uv run pytest -k "not browser"            # skip Playwright tests
uv run playwright install --with-deps chromium   # once, for browser tests
```

If `uv run` is flaky under pyenv, use `.venv/bin/…`. If mypy's incremental cache
throws a disk error, run `mypy --no-incremental --cache-dir=/dev/null`. Under
heavy machine load, test/mypy startup can be very slow — wait rather than assume a
hang.

## Architecture in one screen

- **Temporal pricing is the core idea.** Component prices have non-overlapping
  time windows; an offer is priced with the price valid on **its own
  `entry_date`**. **Cost is never stored** — it's computed by SQL views
  (`v_offer_line_cost`, `v_offer_cost`) mirrored in
  [`app/services/pricing.py`](app/services/pricing.py).
- **Tables** ([`app/models.py`](app/models.py) / [`schema.sql`](schema.sql)):
  `groups`, `components`, `component_prices` (append-only), `customers`,
  `offers`, `offer_components`, `offer_payments`, `recipes`/`recipe_items`,
  `stock_movements` (append-only), `price_sync_state` + `app_settings`
  (singletons), `purchase_articles`/`purchase_links` (Vásárlások).
- Routers under `app/routers/` (one per domain area); services under
  `app/services/`; the external write path is
  [`app/routers/intake.py`](app/routers/intake.py) (`POST /api/intake/offers`,
  bearer token) — cake-order calls it to create external draft offers.
- **Two ports, one process** ([`app/serve.py`](app/serve.py), the image's CMD):
  `:8000` is the whole app, `:8001` only the intake call. Development still uses
  `uvicorn app.main:app`.
- **Daily price sync**: a CronJob runs
  [`app/jobs/price_sync.py`](app/jobs/price_sync.py) (`python -m
  app.jobs.price_sync`) — downloads the árfigyelő XLSX, updates component base
  prices via the temporal mechanism, e-mails a report, and records
  `price_sync_state.last_success_at` (a `/metrics` gauge for staleness alerts).
- **Calendar**: [`app/routers/calendar.py`](app/routers/calendar.py) — `/schedule`
  month view + the tokenized `/calendar/{token}/offers.ics` feed.
- **Recipes** (Receptek): [`app/routers/recipes.py`](app/routers/recipes.py) —
  `/recipes` reusable line sets. Note the router module is `recipes.py` but the
  Jinja dir is `app/templates/recipes/`; the ORM models are `Recipe`/`RecipeItem`
  ("template/Sablon" was the old UI name — never reintroduce it). "Save as recipe"
  from the offer form strips the **Alap** (base-cost) group.

## Conventions & invariants (don't break these)

- **A new offer starts with the components ticked `in_new_offers`** (Munkadíj,
  Rezsi), whatever their type or group. Never go by type 'service' again: it put
  Kiszállítás into every offer.
- **Never store cost.** Query `v_offer_cost` / use `pricing.py`. `entry_date` is
  the immutable pricing anchor; external drafts stay `entry_date = NULL` until the
  chef first saves them (intake writes an explicit SQL `NULL`, not Python `None`).
- **Append-only tables** (`component_prices`, `stock_movements`): correct by
  inserting a new row (new window / correction movement), never update in place.
  A price change (manual or the sync job) closes the open window (`expiration_date
  = now`) and inserts a new one — see `change_price` / `price_sync.apply_price_change`.
- **Hungarian numbers**: amount/price inputs are `type=text inputmode=decimal`,
  parsed in `_helpers.py` (comma decimals, space or dot thousands): **`money_hu()`
  for forints** (`45.000` = 45 000), **`decimal_hu()` for quantities and %**
  (`1.125` stays 1.125, as the form prints it). In `offer-form.js` always
  `parseHu(raw, money)`, never `parseFloat` ("45 000" → 45: it once rewrote a 45 000
  Ft offer to 31 Ft). One case table pins both sides
  (`tests/test_hungarian_numbers.py`). The `amount` filter trims trailing zeros.
- **Accented names: `hu_order()` to sort, `hu_contains()` to search**
  (`services/hungarian.py`). Production's database has the **C locale**, where plain
  `lower()` / `ORDER BY name` get "Á" wrong. Run the tests on a C-locale Postgres
  (the container above, CI): on any other one these bugs do not show.
- **`schema.sql` must match the migrations** — columns, constraint and index names,
  views (`tests/test_schema_sql.py`). Before replacing a view, start from the newest
  migration that defines it, not from memory.
- **A backup import replaces everything**: keep `REQUIRED_TABLES` checked BEFORE the
  first delete (`portability.py`). A new table goes into `_ORDER` but not into
  `REQUIRED_TABLES`, or older backups stop restoring.
- **Writes from other sites are refused** in `main.py` (`Sec-Fetch-Site` / `Origin`),
  except under `/api/`, whose endpoints must therefore authenticate by token, never
  by the Authentik session.
- **Database work never in an `async def` route** (it blocks every other request);
  read a dynamic form in an async dependency, like `purchases._posted_form`.
- **Machines use tokens, humans use Authentik**: the `.ics` feed is token-gated in
  the app AND its `/calendar/` IngressRoute rule skips Authentik. Any new
  machine-accessed endpoint carrying customer data must do the same.
- **The app has no login of its own: inside the cluster a NetworkPolicy guards it**
  (homelab-charts `charts/cake-pricing/templates/networkpolicy.yaml`). `:8000` is
  for Traefik and Prometheus pods only, `:8001` for cake-order only. A new
  in-cluster client needs a rule there — never open `:8000` to it, since that hands
  over the export and the backup restore. `serve.split_by_port` allows the one exact
  path and refuses the rest; keep it that way round.
- **`uv lock` after editing deps** (incl. after a version bump — the lock records
  the package version).
- **Releases are automatic** (`.github/workflows/auto-release.yml`). When a merged
  PR changes anything that goes into the image (`app/`, `migrations/`,
  `alembic.ini`, `schema.sql`, `scripts/`, `Dockerfile`, `.dockerignore`,
  `pyproject.toml`, `uv.lock`), the workflow waits for CI on the merge, bumps the
  **patch** version in `pyproject.toml` + `app/__init__.py` + `uv.lock` (commit
  `chore(release): X.Y.Z (#PR)`), tags `vX.Y.Z`, publishes a GitHub release whose
  notes are the commit subjects since the previous tag, and dispatches
  `build-and-push.yml` for the tag. Tests/docs/CI-only merges and direct pushes to
  `main` don't release. **Minor/major**: set the version by hand in the PR (all
  three files, then `uv lock`); the workflow releases that version instead of
  bumping. Don't push release tags by hand: a manual tag skips the version bump.
- **Deployed image tag**: Renovate bumps `image.tag` in **both**
  `../homelab-charts/charts/cake-pricing/values.yaml` and
  `../ArgoCD/apps/cake-pricing/values.yaml` once the new image is on Docker Hub, so
  there's nothing to edit there by hand. That single tag drives **all three**
  workloads — Deployment, migrate Job, and price-sync CronJob — because the Jobs
  live in the chart (`jobs:` / `cronJobs:`, `common >= 0.6.0`), not as raw
  manifests. Verify with `helm template charts/cake-pricing | grep image:` (expect
  one tag everywhere). The migrate Job runs `alembic upgrade head` **before** the
  new app starts; if its image ever lagged the Deployment, a release with a
  migration would deploy an app whose DB lacks the new column and
  answers 500. Run the full gate set before merging.
- **Docker: builder and runtime use the same Python image.** The venv's interpreter
  is a link into the builder's Python, so both stages are `FROM python:X.Y-slim-*`
  and uv is copied in (`COPY --from=ghcr.io/astral-sh/uv:…`); Renovate then bumps
  both `FROM` lines in one PR. A `uv:…-python3.N` builder against a different
  runtime Python produces an image that can't start.
- **`see_other()` after every write** (commit-before-redirect); the intake API
  **commits before its 201** because cake-order marks its order forwarded on that
  ack.
- **HTMX dual-return**: list routes return full HTML normally, the `_rows`/section
  partial when `HX-Request` is set. Preserve that when adding filters.
- **Multi-select list filters** use the reusable `macros.multiselect` (a native
  `<details>` + checkboxes, no JS); the router param is `list[str] = Query([])`
  and empty = no filter (show all). The offers status filter additionally defaults
  to the *active* statuses on first load via a hidden `f=1` marker that tells
  first-load from an explicit empty selection — keep that marker when editing the
  offers filter form.
- **Both offers-list dropdowns use `macros.multiselect`** — status AND year. A
  native `<select>` popup cannot be styled, so mixing the two looked inconsistent.
  Each renders `data-filter="<name>"` for CSS/tests. Same `f=1` marker semantics:
  first load applies a default (active statuses / the current year), an explicit
  submission wins, and nothing ticked means "no filter", never an empty list.
- **Price-confidence badges** (`offers/_price_flags.html`, shared by the detail
  view and the edit form) distinguish `used_fallback` (amber `$` — priced from the
  earliest row because none covered `entry_date`) from `price_missing` (red `⚠` —
  no price rows at all, line is 0 Ft). Different ICON as well as colour, and both
  carry a `title`; never go back to a bare untranslated label.
- **Mobile layout is test-enforced.** `test_no_layout_escapes_the_phone_viewport`
  sweeps every page at 390px and asserts no element box falls outside it (the
  sidebar is excluded — off-canvas by design). Check ELEMENT BOXES, not just
  `document.scrollWidth`: overflow to the LEFT creates no scrollbar, so it is both
  invisible and unreachable — that is how the offer footer and the year filter
  broke. When adding a flex row, ask whether it wraps on a phone; scope the wrap
  to the media query, since `nowrap` lets desktop items SHRINK into one row while
  `wrap` makes them keep full width and break.
- **Filter dropdown panels**: right-anchored on desktop (the controls sit at the
  right end of the bar, so `left: 0` ran the year panel off-screen) and
  `position: static` on mobile, where no anchor is safe — flowing inline is the
  only thing that cannot escape. Both directions are pinned by
  `test_filter_dropdown_panels_stay_on_screen`.
- **The year filter never hides an open offer** — it narrows done / rejected /
  cancelled only (`DEFAULT_STATUS_FILTER` is the "open" set). Owner's rule: in
  January the December orders still to be baked had vanished.
- **The offers list sorts by `due_date`, not creation** — ascending (nearest
  deadline first) by default, reversed by the `desc` checkbox. `nullslast()` is
  applied in BOTH directions on purpose so undated offers never head the list;
  `Offer.id.desc()` is the stable tiebreak. `entry_date`/`request_date` still drive
  only the year filter + dropdown.
- **The ⚓ marker shows which bound field is fixed.** Every anchor change goes
  through `setAnchor()` in `offer-form.js` — never assign `anchor` directly, or the
  marker will silently disagree with the behaviour it describes. Hidden until JS
  activates it, so a no-JS page shows no misleading marker.
- **The `Extra` group prices differently.** A line edited there (candle, sparkler
  agreed at handover) forces the profit%/price binding to re-anchor on the **pct**,
  so the FINAL PRICE rises by the add-on plus its margin — the chef is never paid
  less for saying yes. Every other group keeps the "last edited wins" rule. The
  server marks the group with `data-pricing-extra` (name in
  `models.EXTRA_GROUP_NAME`; `Alap` and `Extra` cannot be renamed in the UI) so `offer-form.js` never hardcodes it; the listeners
  are capture-phase and include `click`, because the stepper and delete buttons
  write `.value` programmatically and fire no `input` event.
- **`tests/conftest._reset_db` must mirror the seeded groups** (baseline + any
  migration that adds one, e.g. 0007's `Extra`) or tests cannot find a group the
  app depends on.
- **Rejected and cancelled offers hold no stock** (`stock.NEVER_DELIVERED`): their
  boxes go back on save, and are taken again if the status changes back. Every other
  status, drafts included, keeps consuming.
- **Offer notes are never anonymized**: by the owner's rule they describe the cake,
  not the person.
- **Lemondás (cancelled) is won-then-undelivered**, not rejected. It counts as WON
  (and so must stay in `SENT_OUT`, or win_rate exceeds 100%) and brings revenue — but its
  revenue is `paid` ONLY, never the quoted price, since the cake was never made. It
  contributes no cost, so the kept deposit gets its own `cancellation` row in the
  breakdown; folding it into Üzleti profit would read as margin on delivered work.
  It is also sticky in `_auto_status`: recording the kept deposit changes `paid`,
  which would otherwise flip the offer straight back to Előlegezve or Kész.
- **`offers.paid` is a derived total — never write it anywhere but
  `_apply_payments`.** It is the SUM of `offer_payments` (NULL when none), kept as a
  column so the auto-status rule and every stat read one value. Any new write path
  (an import, a script, a new endpoint) must keep `paid == SUM(lines)`, or Bevétel
  and Fizetési mód silently disagree. The portability importer backfills pre-0009
  backups for exactly this reason.
- **Bevétel is cash received, on every status** — never a quote. Two figures sit
  BESIDE it and are never part of it: **Tervezett bevétel** (final − paid on
  ONGOING orders: draft/sent/accepted/deposit — still to come) and **Hiány** (final
  − paid on Kész orders, nothing paid counting as 0 — a collection error, money
  that will not come). For refused/cancelled orders the gap counts as neither. These
  are the owner's definitions; the full table is in ARCHITECTURE §7 and pinned
  status-by-status in test_profit.py.
- **Hiány is not a discount.** `done_split.shortfall` is quote − CASH: money that
  should have arrived and did not, so it should normally be **zero** (a non-zero
  value means something went wrong upstream). An intentional price cut is a
  quote − COST decision and shows up as *negative* `biz_profit` — which must never
  be clamped to zero, or the reconciliation breaks.
- **The stats reconciliation is an invariant, not a nicety**: Kész breakdown +
  Üzleti profit = Bevétel. Any new money row must keep it, and must be checked
  against ALL payment shapes (tip / shortfall / unpaid / unquoted / neither) —
  testing only the happy path is how a 533 Ft discrepancy reached production.
- **The árfigyelő feed is not trustworthy row-by-row.** A product appears once per
  chain and a chain occasionally publishes nonsense (Koronás cukor 1 kg listed at
  2990 next to 318/331), so `parse_prices` takes the **median**, never the mean —
  one bad row used to move the price to 1213 Ft. The file is also republished
  intra-day, so a sync can land on a bad snapshot that is gone an hour later. With
  only two rows the median cannot arbitrate, so those are marked unreliable and
  the last known-good price is KEPT and reported rather than overwritten. A zero is
  not a price: such a row is skipped.
- **A recalc response built from an older form is discarded, never swapped in.**
  The server redraws `#sections` from the form as it was when the request left, so
  swapping a stale response wipes whatever the chef added meanwhile. Every edit
  bumps `_edits` in `offer-form.js`; keep new line-editing code calling `edited()`
  (or `cpRecalc`, which does). Guarded by
  `test_an_edit_made_during_a_slow_recalc_is_not_lost`, which runs under 1.5 s of
  simulated latency.
- **Every `/static` script and stylesheet carries `?v={{ version }}`.** A release
  must never be half-cached: 1.25.0 shipped the new offer form next to a cached
  1.24 `offer-form.js`, and the Fizetés button did nothing until a hard reload.
  `tests/test_static_versioning.py` scans the template sources and fails on any
  reference that forgets it.
- **Profit % is DERIVED, never stored** — like cost. The offer form shows
  `final_price / calculated_price - 1`; only `app_settings.default_profit_pct`
  (Beállítások, a seeded singleton) is persisted, and it *only* prefills a
  not-yet-priced offer. The two footer fields are bound in `offer-form.js`:
  editing either recomputes the other, and a cost-base change follows whichever
  was edited last (initially the %). Never add an `offers.profit_pct` column.
- **Money/percent inputs are `type=text inputmode=decimal`** (parsers: see
  **Hungarian numbers** above), so the Hungarian comma survives any browser locale —
  `type=number` silently discards "12,5". This covers final_price, paid, profit % and
  the amounts.
- **`app_settings` is a seeded singleton**: `tests/conftest._reset_db` restores it
  (UPSERT) rather than truncating, or a saved default leaks between tests.
- **Raw SQL in `stats.py`** is intentional; interpolate only module constants /
  the fixed `flavor`/`theme`/`sponge` identifiers, and always **bind** user values.
  Use `CAST(:year AS INTEGER)` (not `:year::int`, which breaks SQLAlchemy binds).
- **Prefer the server-rendered / native-HTML option; add JS only for genuine
  interactivity.** Check first whether a Jinja expression, CSS, or a native element
  does the job (`macros.multiselect` is a `<details>` + checkboxes with no JS). But
  *don't drop live behaviour to avoid JS*: values the chef watches while typing DO
  need a script — server-render them for the no-JS/first-paint case and enhance from
  there (see **Slice count** below: Jinja renders it, `offer-form.js` keeps it
  live). Inline `<script>`/`onclick` is permitted here (no strict CSP, unlike
  cake-order), but external files are still preferred.
- **If JS must re-implement a Python formatter, pin the parity with a test.**
  `offer-form.js` mirrors `templating.format_huf` (whole forint, U+00A0 separators)
  and carries its own `roundHalfToEven` because Python's `round()` is half-to-EVEN
  while JS `Math.round` is half-UP (12500.5 → 12500 vs 12501).
  `tests/test_huf_js_parity.py` executes the shipped JS under node and diffs it
  against Python — keep it green when touching either side.
- **Slice count** is `offers.portions` (Szelet) — set by intake OR the chef, always
  optional here (cake-order makes it mandatory for its per-slice cake types). It
  renders as `t('offers.portions_short')` → "12 szeletes" in the list/calendar, and
  with a final price yields `t('offers.per_portion')`. Per-slice money is always
  derived from **`final_price`, never `paid`**.
- **Choice fields that arrive from intake are FREE TEXT here.** cake-order owns the
  option list (slugs + hu/en/de labels in its `i18n.py`) and sends the **Hungarian
  display name**; this app stores it verbatim in a plain `Text` column, so the chef
  can also type anything. That is why `theme`/`flavor`/`sponge` are not enums and
  why stats can group them by value. Adding another such field = column + migration,
  `IntakeOffer` field, offer-form input, list/calendar display, and a `_top()` call
  in `stats.py` (mirror `sponge` for the full checklist).
- **Címke / Gyártmánylap PDFs: escape FIRST, then markup.** The chef's template is
  rendered in a sandboxed Jinja env with autoescape OFF, then
  `markup.blocks()` HTML-escapes everything and only then turns `==x==` /
  `**x**` / `__x__` into tags. Never pass pre-built HTML through the template
  (the ingredient table goes in as a random token, substituted last), never hand
  it an ORM object, and keep WeasyPrint on `URLFetcher(allowed_protocols=())`.
  The **Extra** group (candles, sparklers) is on neither document (owner's rule).
  Ordering: only `type='ingredient'`, g = ml, a `db` line weighs 1 g. Names are
  `printed_name()`: the Megjelenítési név (`display_name`) AS TYPED (brands like
  Nutella keep their capitals), or else `name` lower-cased — use it for ordering,
  merging (case-insensitive) and allergens alike. The label merges only entries
  whose sub-ingredient lists ALSO match; never merge differing lists (one would be
  dropped, with its allergens). Template
  columns are NULL = built-in default (`documents.DEFAULT_*`). The two PDF
  buttons must stay AFTER Save in the form (Enter fires the first submit button).
  The runtime image needs Pango + a font (`Dockerfile`, and the CI apt step).
- **Allergens are found by the app, not typed** (`services/allergens.py`): the chef
  records plain text, marking happens at render time and is never stored. A missed
  allergen is a health risk, a needless mark is not: add an exception only for a
  word that can never contain the allergen, with a test in both directions
  ("zab" is in "szabályozó", "sajt" in "sajtolt", "rozs" in "rozsmaring"). Lecithin
  (E322) is always marked unless it says napraforgó or repce (owner's rule). What the
  text does not say ("lecitinek", "liszt") is warned about, never guessed.
- **Vásárlások: one price source per component.** A component WITH a `product_id`
  belongs to the árfigyelő sync; receipts never price it and it is not offered for
  linking. A receipt price is applied only if the purchase is NEWER than the
  current price, is the SHELF price (never the coupon price) where the receipt prints
  one (the older SPAR layout prints only the PAID price, see the SPAR rule
  below) and goes through the chef's review (±50% and `pack_guessed` arrive
  unticked). Handing a component to
  the sync must REBASE it to the feed's pack (`_id_proposal`): the sync writes the
  feed's pack price against the base amount. The rebase writes the ÁRFIGYELŐ's
  price (`arfigyelo_price`, stored at import) — never the receipt, which can be
  years old; only an untrusted feed price falls back to the current unit price. A
  refused handover (unit mismatch) keeps receipt pricing. A component created
  from an article ("Új alapanyag") follows the same rule at birth.
  Suggestions go through the 3-letter-fragment index in `link_suggestions` —
  scoring every article against every component took 10 s per page view. **No receipt is ever stored** — only
  `purchase_articles` (latest shelf price per article). The bookmarklet only
  downloads a file on lidl.hu; never add a Lidl login/token to the app. Parser
  rules in `receipts_lidl.py` each come from a real-receipt failure — keep the
  reconciliation (lines = RÉSZÖSSZEG) green before changing them.
- **SPAR receipts are MySPAR PDFs, and the parser refuses to guess.** They carry
  no article number (the name is the id). **There are two register
  layouts.** The older one has no shelf price (the PAID price, sale included) and no
  quantity — a multi-buy is one line with the total, given away
  only by the bottle deposit after it (n × 50 Ft per bottle → split n ways;
  shown as "fizetett ár" in the UI). The szupermarket layout prints a name-only
  row + `n DB * unit Ft/DB  amount`, discounts as `eC00 … -n` rows, `MYSPAR KUPON`
  1 Ft markers and `ÖSSZESEN:` — there the unit price IS the shelf price and the
  discount goes to `line.discount`, never into the price. Because that layout prints the
  quantity, a deposit never splits a line there (one 6-pack + 300 Ft deposit is
  NOT 6 × the price / 6); it only has to fit the quantity above it. The "fizetett ár"
  badge is therefore per ARTICLE, not per shop: `purchase_articles.paid_price`
  follows the receipt its latest price came from (`Receipt.paid_prices`, true
  only for the older SPAR layout; 0014 backfilled existing SPAR rows, and the
  backup importer does the same for a pre-0014 bundle). Any row neither layout
  explains makes the whole receipt *unreadable* — none of its prices are
  imported, the count is reported — because a skipped quantity or coupon row
  would turn a multi-buy total into a unit price. Teach `receipts_spar.py` a new
  row only from a real receipt that shows it; never commit a real receipt (the
  tests render an invented one with WeasyPrint). One upload may mix Lidl JSON
  and SPAR / Auchan PDFs (`_parse_file` sniffs the content), all-or-nothing.
- **Auchan receipts are app PDFs in the SPAR szupermarket layout** (shelf price,
  `n db * unit Ft/db` rows, discount rows), parsed by `receipts_auchan.py` with
  the same refuse-to-guess rule. The shop is recognised by "Auchan" in the
  header, NEVER by the city or the file name (`Budakalász_…_nyugta.pdf`): every
  store is one `source = "auchan"`, and the store number (`Üzlet:`) goes into the
  ticket id so two stores never merge. `fC00 … 1` is a POSITIVE row (a rounded
  loyalty forint taken back) — the receipts reconcile only that way. Its
  `VISSZAVALTASI DIJ` deposit is never a multi-buy count (Auchan prints the
  quantity). Names are cut at 20 characters, so `import_receipts` skips any
  name seen at two prices on one receipt (two products, one cut name). Receipt
  PDFs share `receipts.pdf_text` (≤ 2 MB, ≤ 10 pages: Auchan's run to 3).
  The iPhone Shortcut path, `POST /api/purchases/receipts`, is a machine
  endpoint: `RECEIPTS_TOKEN` bearer, its own Authentik-skipping IngressRoute
  rule, ONE PDF as the raw body, commit before the plain-text answer. It must
  keep going through the router's `_parse_pdf` (the one PDF path the upload page
  shares: `pdf_text` once, then the Auchan or SPAR parser by content) +
  `import_receipts` — never a second parser — and keep the size bound on the
  STREAMED body, not only Content-Length.
  Chef instructions: `docs/spar-parancs.md`.
- **Árfigyelő name matches (SPAR / Auchan have no barcode on the receipt).**
  The import searches the receipt SHOP's own feed rows by name
  (`arfigyelo_match.FeedIndex`) and stores up to 6 candidates in
  `purchase_articles.arfigyelo_matches` (JSONB, 0015) — for that upload's articles
  and the shop's already-linked ones. The product TYPE must be on the receipt (a
  category word, or the name's last word strictly): that is what keeps
  "MASCARPONE" off a mascarpone-flavoured yoghurt. On /purchases each component is
  ONE block: its receipt line first, then the dropdown (árfigyelő name + the
  MEDIAN price for its pack — what a handover writes), "egyik sem" by default.
  A pick hands the component over exactly like an id handover (`_hand_over`:
  rebase to the feed's pack) and wins over a ticked receipt price; `apply`
  re-derives the options, so a posted id it did not offer is ignored. Not offered
  when a linked article already has an exact `arfigyelo_id` (Lidl), nor for a
  pack in another unit.
- **Calendar money**: unpaid → final price; partly paid → "paid / final" +
  method(s); fully paid → paid + method(s) (`calendar.money_line`, shared by the
  month view and the .ics description).
- **i18n**: user-facing strings via `t()`; add to the Hungarian catalog.
- **CI parity** with cake-order (Postgres service + `alembic upgrade head`), plus
  Playwright Chromium.
- **Python 3.14**: parenless `except A, B:` (PEP 758) is valid; ruff removing the
  parens is correct.
