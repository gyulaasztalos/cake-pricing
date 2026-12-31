# cake-pricing — Architecture

Extended, self-contained documentation for humans and AI assistants who need to
add a feature or troubleshoot a bug. Pairs with [`README.md`](../README.md)
(what/how-to-run), [`CLAUDE.md`](../CLAUDE.md) (quick orientation), and
[`schema.sql`](../schema.sql) (annotated DDL). The `§` references in code
comments point to a **private** `PLANNING.md` that is not in this public repo;
everything needed to work in the code is captured here.

---

## 1. The big picture

cake-pricing is the **internal, staff-only** tool that turns cake ideas into
priced offers, and doubles as the catalog + inventory + customer + statistics
system. Unlike its public sibling cake-order, the database here is the **system
of record**, not a buffer.

The defining idea is **temporal pricing**: component prices change over time, and
an offer must always reflect the price that was valid on **its own pricing date**.
Cost is therefore **never stored** — it is computed on the fly from the price
history, so re-opening a two-year-old offer shows the same numbers it always did.

```
   cake-order (public) ──bearer token──▶  POST /api/intake/offers  ──▶  external DRAFT offer
                                                                        (no pricing date yet)
   Chef (browser) ──Authentik forward-auth──▶  cake-pricing UI  ──▶  PostgreSQL (CNPG)
                                                     │
                                                     └── SQL views compute cost/margin/stock
```

## 2. Code layout

```
app/
  main.py            FastAPI factory: no-store + cross-site-write middleware,
                     /healthz /readyz /metrics, router includes, / → /offers.
  serve.py           Production entrypoint: :8000 whole app, :8001 intake only (§11).
  config.py          Settings from env (locale, tokens, SMTP…).
  db.py              Engine + SessionLocal + get_session() dependency.
  models.py          ORM mirror of schema.sql.
  i18n.py            Hungarian catalog + t(key) (i18n-ready for more locales).
  templating.py      Jinja env + filters (huf, amount, date, datetime).
  routers/
    offers.py        Offer list/detail, create/edit form, live HTMX recalc,
                     apply/save recipe, copy→new draft, delete.
    components.py    Component CRUD + price windows.
    groups.py        Component groups: create + rename (Alap/Extra are fixed).
    customers.py     Customer CRUD, history, anonymization.
    recipes.py       Recipes (reusable line sets) — /recipes.
    inventory.py     Stock list, receive deliveries, corrections.
    stats.py         /stats dashboard (KPIs + charts).
    settings.py      JSON export/import (portability), default profit %,
                     Címke/Gyártmánylap templates + sticker size.
    documents.py     POST /offers/label.pdf + /offers/production-sheet.pdf.
    intake.py        POST /api/intake/offers — the one external write path.
    purchases.py     Vásárlások: receipt-export upload, links, price review (§10a).
    _helpers.py      see_other() (commit-before-redirect), get_or_404(),
                     decimal_hu() / money_hu() (Hungarian numbers).
    calendar.py      /schedule month view + the tokenized .ics feed.
  services/
    pricing.py       Temporal price selection + line-cost math (mirrors views).
    offers.py        Group view-models for the form; save lines + resync stock.
    stock.py         Stock-movement ledger helpers; per-offer consumption sync.
    stats.py         Aggregate read-model + server-rendered SVG bar charts.
    calendar.py      .ics generation + month bucketing (Europe/Budapest).
    price_sync.py    XLSX download/parse + temporal price reconciliation.
    arfigyelo_match.py  The árfigyelő searchable by product name and shop (§10a).
    hungarian.py     hu_order() / hu_contains(): accented sorting and search.
    purchases.py     Receipt import, name matching, price proposals (§10a).
    receipts.py      Shop-neutral Receipt / ReceiptLine every receipt parser yields.
    receipts_lidl.py The lidl.hu receipt-export parser (first purchase source).
    receipts_spar.py The MySPAR receipt-PDF parser (second purchase source).
    receipts_auchan.py The Auchan receipt-PDF parser (third purchase source).
    mailer.py        SMTP send of the price-change report e-mail.
    portability.py   Export/import serialization.
    documents.py     Címke/Gyártmánylap: ingredient ordering, sandboxed Jinja,
                     WeasyPrint PDF (no URL fetching).
    allergens.py     Finds the EU's 14 allergens in plain Hungarian text; unclear words.
    markup.py        The chef's ==allergen== / **bold** / __underline__ → safe HTML.
  jobs/price_sync.py Daily CronJob entrypoint (python -m app.jobs.price_sync).
  metrics.py         Custom /metrics gauge: last price-sync success (per scrape).
schema.sql           Annotated DDL: tables, constraints, and the cost/stock views.
migrations/          Alembic, 0001 … 0017; schema.sql is their annotated end state.
tests/               pytest; DB + Playwright browser tests (skip without deps).
```

## 3. Data model

Fourteen tables (see [`app/models.py`](../app/models.py) / [`schema.sql`](../schema.sql); a test compares the
latter with the migrated database, so a migration must update it too).
Conventions: mutable tables carry `entry_date` + auto-updated `update_date`;
append-only tables carry `entry_date` only. Money is `Numeric(12,2)` HUF;
quantities/multipliers `Numeric(12,3)`.

| Table | Role | Notes |
|-------|------|-------|
| `groups` | Offer/catalog sections | `sort_order` drives display order (a new group goes last); `Alap` and `Extra` are looked up BY NAME (`models.PROTECTED_GROUP_NAMES`), so the UI refuses to rename them |
| `components` | Priced building blocks | `type ∈ {ingredient, service, stock_item}`; optional `product_id` (Termék azonosító) + `price_missing_at` (sync warning); `allergen`, `sub_ingredients` and `display_name` for the Címke/Gyártmánylap (§9a); `in_new_offers` = every new offer starts with it (Munkadíj, Rezsi) |
| `component_prices` | **Temporal, append-only** price history | half-open `[effective_date, expiration_date)`; a GiST **EXCLUDE** constraint forbids overlapping windows per component |
| `customers` | People/orgs | `anonymized_at` is set when the chef anonymizes the customer (a button — nothing does it on its own): name, contact and customer notes are scrubbed. Offer notes stay: they describe the cake, not the person (owner, 2026-12-23) |
| `offers` | The core entity | see lifecycle below |
| `offer_components` | Offer line items | `(component_id, amount)` |
| `recipes` / `recipe_items` | Recipes | reusable line sets to seed offers |
| `stock_movements` | **Append-only** inventory ledger | `reason ∈ {delivery, order, correction}`; `order` movements carry `offer_id` |
| `offer_payments` | Payment lines of an offer | method + positive amount; `offers.paid` is their sum |
| `app_settings` | Singleton (id=1) | default profit %, document templates, sticker size |
| `price_sync_state` | Singleton (id=1) | `last_success_at` of the daily price-sync job (read by `/metrics`) |
| `purchase_articles` | Shop articles seen on uploaded receipts | latest shelf price + date only; **no receipt is stored**; `arfigyelo_id/_pack/_unit` when the árfigyelő publishes it (§10a) |
| `purchase_links` | Article ↔ component, with the pack size | in the component's own unit; `pack_guessed` keeps its prices unticked until confirmed |

### Offers: lifecycle & the two provenances
- **Status**: `draft → sent → accepted → deposit → rejected → done`, plus
  `cancelled` (Lemondás) (CHECK-constrained). Payments are recorded as
  **`offer_payments`** lines — method (`transfer`/`cash`/`revolut`, CHECK-constrained)
  and a positive amount; one offer may have many, the same method repeating.
  `offers.paid` (Fizetve) is their **denormalized SUM**, written ONLY by the router's
  `_apply_payments` on save and never accepted from the form (the read-only field has
  no `name`), so it cannot drift; NULL when there are no lines. That total auto-sets
  the status: below the final price → `deposit` (Előlegezve), at or above → `done` —
  but only when the total CHANGES, so re-splitting the same amount across methods
  keeps a manually chosen status. Migration 0009 turned every existing Fizetve into one
  `cash` line; the importer backfills older backups the same way.
- **`source`**: `internal` (built by the chef) or `external` (came from cake-order).
- **`entry_date` is the pricing reference date** and is *immutable once set*. For
  external drafts it is **NULL** until the chef first saves/prices the offer —
  `request_date` records when the customer submitted. (This NULL-until-priced rule
  is why the intake API writes an explicit SQL `NULL`, see §5.)

## 4. The pricing model (the heart of the app)

Cost is computed, never stored. Two SQL views ([`schema.sql`](../schema.sql)) are
the source of truth, and [`app/services/pricing.py`](../app/services/pricing.py)
is their Python mirror for live recalc on the not-yet-saved form.

- **`v_offer_line_cost`** — for each offer line, a `LATERAL` join picks exactly
  one `component_prices` row: the window that **covers the offer's `entry_date`**,
  else the **earliest** price as a fallback (so a missing window never silently
  drops the line). `line_price = ROUND(amount / base_amount * base_price, 0)`
  (whole HUF). An undated (unpriced external) draft has no rows at all. Both
  candidates are single index lookups (0017): sorting a component's whole price
  history per line made Statisztika slower with every daily price change (5.2 s →
  0.4 s on 40 000 lines × 100 prices).
- **`v_offer_cost`** — `calculated_price = SUM(line_price)` per offer, plus
  `final_price` (the chef's quote) and `price_delta = final − calculated`.
- **`v_component_stock`** — `SUM(qty_delta)` per component.

**Why "temporal" matters:** the price chosen depends on the offer's `entry_date`,
not `now()`. Editing an old offer's lines re-sums *its* historical prices; it does
**not** re-price at today's rates. `save_offer_lines()` never touches
`entry_date`.

> When you touch pricing, keep the Python (`pricing.py`) and SQL (views) in step —
> tests assert they agree (e.g. `test_integration.py`).

## 5. Intake API — the one external write path

[`app/routers/intake.py`](../app/routers/intake.py), `POST /api/intake/offers`,
is the *only* way the outside world writes here. It is deliberately narrow:

- **Auth**: a bearer token (`INTAKE_TOKEN`), compared with `hmac.compare_digest`
  on bytes. Empty token → `503` (disabled). Reachable both via the ClusterIP
  service (cake-order calls it directly on the intake-only port `:8001`, bypassing
  the ingress, see §11) and via the Authentik ingress (forward-auth first); the
  token is required either way.
- **Effect**: find-or-create a **non-anonymized** customer matched on the e-mail
  (anchored match to avoid `ann@x` attaching to `joann@x`), then insert an
  **external draft** offer with `request_date` and an explicit `entry_date = NULL`
  (a plain Python `None` would let the column default `now()` price the draft).
- **Durability**: it **commits before returning 201**, because cake-order marks
  its order `forwarded` on that ack — the same commit-before-acknowledge rule as
  `see_other()`.

## 6. Inventory

[`app/services/stock.py`](../app/services/stock.py). Current stock is
`SUM(qty_delta)`. Saving an offer calls `sync_offer_consumption()`, which is
idempotent: it deletes that offer's existing `order` movements and re-creates one
negative movement per **stock-item** line — or none when the offer is **rejected or
cancelled** (`stock.NEVER_DELIVERED`): the cake was never handed over, so its boxes
are back on the shelf, and are taken again if the status is changed back. Migration
0016 did this for the offers already refused, and a backup import does it for older
bundles. Deleting an offer removes its movements via FK cascade. Zero stock is **warning-only** — never blocks a save.

The list also values the shelf: each row is `on_hand / base_amount * base_price`
(whole HUF, via `pricing.price_from_rows`, so it rounds exactly like an offer
line), floored at **0** for a zero/negative balance so an over-consumed item never
subtracts. The total sums the rows **currently displayed**, so it follows the
search and "only low" filters. Balances (`on_hand_for`) and prices (`prices_for`) are
fetched once for all items, not per row.

## 7. Statistics (`/stats`)

[`app/services/stats.py`](../app/services/stats.py) +
[`app/routers/stats.py`](../app/routers/stats.py). A pure read-model over `offers`
+ `v_offer_cost`. One `year` param drives the scope: **none → all-time KPIs + a
per-year series**; **`YYYY` → that year + a per-month series**. An offer's
period is its **deadline** — `COALESCE(due_date, entry_date, request_date)`,
bucketed in Europe/Budapest: the month the cake is made and paid for, falling back
to the creation date only for an offer with no deadline yet, so nothing drops out
of the year views. Új ügyfelek still counts customers by creation date.
Charts are **server-rendered SVG** (no JS/deps); every dynamic label is escaped.
Only aggregates are shown, so anonymized customers keep contributing to totals
without being identifiable.

**Bevétel is money actually received**: `Σ COALESCE(paid, 0)` over every offer,
whatever its status — the same population the **Fizetési mód** table sums per
method, so the two always agree. A quote never counts; a deposit on an unfinished
order does. (Before 1.25 it was `COALESCE(paid, final_price)` over finished work
only, which still counted a finished order's QUOTE when no payment was recorded.)
`WON` is a separate question — "did I win the offer?" — and drives the win rate.
The average offer value is the mean final price of a Kész order, since a cash total
over every status cannot give it.

The owner's definitions, per status (pinned row by row in
`test_bevetel_tervezett_and_hiany_follow_the_owners_definitions`):

| figure | applies to | amount |
|---|---|---|
| **Bevétel** | every order | money received (Σ payments) |
| **Tervezett bevétel** | `ONGOING` = draft, sent, accepted, deposit | final − paid, when short or unpaid |
| **Hiány** | done (Kész) | final − paid, when short or unpaid (a collection error) |
| **Borravaló** | done | paid − final, when overpaid |
| — | rejected, cancelled | the difference counts as neither |

Tervezett bevétel and Hiány are **not money received**, so they are KPIs beside
Bevétel, never part of it. **Kész munkák bontása** reconciles to Bevétel — its
finished-work rows are Kész-only, and received money on other work gets its own row:

> **`base_rows + materials + biz_profit.total + tip − shortfall
> + cancellation + open_deposits = kpis.revenue`**,
>
> Hiány is SUBTRACTED here because cost + Üzleti profit add up to the QUOTE, and a
> short-paid order brought in less than that. Tervezett bevétel does not appear in
> the block at all. `open_deposits` is money received on ONGOING orders;
> `cancellation` is a fee kept on a cancelled order (a refused offer should carry
> no payment, but if one does it lands here, or the block would stop adding up).
> and it must hold for EVERY payment shape, not just the happy one. `tip` is
> floored at zero, so `shortfall` (Hiány — quoted more than was ever collected)
> carries the other direction — without it the total overshot Bevétel by the
> shortfall. Profit falls back to `COALESCE(final_price, paid)` so an offer that
> was paid but never quoted still balances, and the cost queries skip offers with
> neither value, which would otherwise add cost against no revenue. Parametrised
> over all five shapes by
> `test_the_breakdown_reconciles_for_every_payment_shape`, plus the cash-basis
> cases in `test_profit.py` (deposits on open orders, Tervezett bevétel vs Hiány). `Stats.done_total` computes exactly that and is rendered as
> the bold **Összesen** row, so the identity is visible on the page rather than
> implied — which is why the profit row is deliberately repeated inside the
> breakdown even though it also has its own block. Compute the bottom line in the
> service, never in the template, so the number shown and the number asserted come
> from one code path. Pinned by `test_the_done_breakdown_reconciles_to_revenue`
> and `test_the_stats_page_shows_the_identity`.

**Üzleti profit** (`biz_profit`) and the **Kész money split** (`done_split`) are
both scoped to `done`: only a finished job has earned its Munkadíj and its tip,
and restricting to it avoids the part-payment distortion a `deposit` offer would
cause (partial revenue against full cost). Profit is `final_price −
calculated_price` — the pricing decision — so it deliberately ignores `paid`.
`avg_pct` is the **mean of each offer's own markup**, not total/total, matching
the % shown on the offer sheet; it is `FILTER`ed to offers with a positive cost so
a line-less offer cannot divide by zero (such an offer still counts in `total`).

Per-slice figures (`by_portions`, `avg_per_portion`) cover only offers that have
BOTH a slice count and a final price — the only ones from which a Ft/slice can be
derived. The overall average is the **mean of each offer's own per-slice price**
(not total revenue / total slices), so one large cake cannot dominate it.

> The raw-SQL is intentional (grouping + timezone extraction). Interpolated
> fragments are module constants or the fixed identifiers
> `flavor`/`theme`/`sponge`; the
> only user value (`year`) is always a **bound param** — hence the scoped
> `S608` ignore in `pyproject.toml`. Note `:year::int` breaks SQLAlchemy's bind
> parsing (it protects `::` casts), so the code uses `CAST(:year AS INTEGER)`.

## 8. UI conventions

- **HTMX partials**: list pages render full HTML on a normal GET and just the
  `_rows`/section partial when `HX-Request` is present. Keep that dual-return
  shape when adding list filters.
- **`see_other()`** (commit-before-redirect) after every create/edit/delete —
  `get_session()` commits in teardown *after* the response, so a slow host could
  otherwise redirect to a list that reads stale data.
- **The offers list's year filter narrows finished offers only** (done, rejected,
  cancelled). An open one always shows, whatever year it was created in: the list
  defaults to the current year, and in January the orders taken in December used to
  disappear from it.
- **Money/format filters** live in `templating.py` (`| huf`, `| amount`, `| date`).
- This is an **internal app**, so (unlike cake-order) inline `<script>`/`onclick`
  is allowed — there is no strict CSP here.
- **i18n**: all strings via `t()`; Hungarian is the only catalog today but the
  layer is ready for more.

## 9. Calendar (Naptár)

[`services/calendar.py`](../app/services/calendar.py) +
[`routers/calendar.py`](../app/routers/calendar.py). Two deliberately separate
paths (PLANNING §Calendar):
- **`/schedule`** — the human month view, behind Authentik. Row-per-day, every day
  of the month; click a day → new offer with that `due_date` pre-filled.
- **`/calendar/{token}/offers.ics`** — the machine feed. Calendar apps can't do
  Authentik forward-auth, so the IngressRoute gives `/calendar/` its own rule
  with **default-headers only**; the path carries an unguessable `CALENDAR_TOKEN`
  the app verifies (empty token ⇒ 404). One all-day VEVENT per offer
  (UID `offer-<id>`), RFC 5545 escaping/CRLF/**octet-based folding** (Hungarian
  accents are 2 bytes). Deadlines are bucketed by their **Europe/Budapest** date
  (stored UTC). Rejected offers are excluded. Subscription URL lives on Beállítások.
- **Money on the calendar** (`calendar.money_line`, used by both the month view and
  the feed description): nothing paid → the **final price** (still to collect);
  partly paid → **"paid / final"** + the method(s); fully paid (or unquoted) → the
  **paid amount** + method(s), each method once in first-used order
  ("Utalás + Készpénz"). Payments are eager-loaded with the offers (no N+1).

## 9a. Címke & Gyártmánylap (PDF documents)

[`services/documents.py`](../app/services/documents.py) +
[`services/markup.py`](../app/services/markup.py) +
[`routers/documents.py`](../app/routers/documents.py). Two buttons under the offer
form **submit the form** (`formaction` + `formtarget=_blank`, `formnovalidate`) to
`POST /offers/label.pdf` / `/offers/production-sheet.pdf`, so the PDF matches the
screen, unsaved edits included; nothing is written. They sit AFTER Save in the DOM
because Enter in a field fires the form's *first* submit button.

1. **Collect** only `type='ingredient'` (Alapanyag) lines, never the **Extra** group
   (candles, sparklers: not part of the cake); sort descending by
   amount — g and ml equal (kg/l ×1000), any other unit (`db`) weighs **1 g
   regardless of count** (owner's rule). A line belongs to its component's group,
   so sugar in both sponge and filling is two same-named components: the sheet keeps
   one column per **component group** (by `sort_order`), the label merges by
   **printed name + unit** so it lists "kristálycukor" once. The printed name is
   `components.display_name` (Megjelenítési név) **exactly as typed** when set
   (brands keep their capitals: Nutella), else `name` **lower-cased**
   (`documents.printed_name`). Merging ignores case, and needs the same
   **sub-ingredient list** too: two same-named products with different contents
   (two mascarpone brands) stay two label entries, so no list — and no allergen
   marked in it — is ever dropped. The allergens in names and lists are marked here
   by [`services/allergens.py`](../app/services/allergens.py), at render time: the
   stored text stays as typed, so a new word in the list reaches every component.
   Only the allergen part of a compound is marked (Commission guidance C(2017) 4864,
   point 16). Lecithin (E322) is marked unless the text says napraforgó or
   repce.
   `components.allergen` and a hand-made `==x==` only add what the app
   does not recognise. The component form shows the same result live
   (`POST /components/label-preview`, writes nothing) with a warning for words whose
   source is missing. `{{ allergens }}` lists the common names (vaj → tej).
2. **Render** the chef's template (`app_settings.label_template` /
   `production_sheet_template`; NULL = the built-in default, so improving the
   default reaches uncustomised installs) in an **`ImmutableSandboxedEnvironment`**,
   autoescape off, `trim_blocks` off (an inline `{% endif %}` at a line end must not
   eat the paragraph break). Only plain values/dataclasses go in — never ORM
   objects. `*` and `**` are intercepted (repeat ≤ 10 000, exponent ≤ 100) so one
   expression cannot exhaust memory. Any error (syntax at save → 422 on
   Beállítások; runtime → 422 page in the new tab) is a `DocumentTemplateError`,
   never a 500. The settings row (templates, sticker size, default profit %) is in
   the export bundle; a backup without it leaves the current settings alone.
3. **Escape, then markup**: the whole rendered text is HTML-escaped and only then
   are `==x==` (bold+underline = allergen), `**x**`, `__x__` turned into tags, so no
   input (component names, intake-supplied themes, the template) can inject HTML.
   The ingredient table is the one HTML block: it travels as a random per-render
   token and is substituted last.
4. **PDF** with WeasyPrint and a `URLFetcher(allowed_protocols=())` — nothing is
   ever fetched (no SSRF, no `file://` reads). The sticker retries 10 → 4 pt until
   it fits ONE page of the configured size (`label_width_mm/height_mm`, 20–300,
   CHECK-constrained). The runtime image installs Pango + DejaVu fonts for this.

## 10. Daily price sync (automatic price update)

[`services/price_sync.py`](../app/services/price_sync.py) +
[`jobs/price_sync.py`](../app/jobs/price_sync.py). A k8s **CronJob** (08:00
Europe/Budapest, `timeZone` set so no DST maths) runs `python -m
app.jobs.price_sync`:
1. download the *árfigyelő* XLSX (`PRICE_SYNC_URL`);
2. parse **column A** (Termék azonosító — arbitrary text, matched **exactly**;
   mostly digit strings but ~5% chain-prefixed like `aldi-10026`) → **column I**
   ("Maximum ár", Hungarian comma). A product id appears once per store chain, so
   their **median** is taken, to whole forint; two wildly different rows are not
   trusted, and a **zero** is not a price (the row is skipped, so a product with
   nothing else is reported as not found and keeps its price);
3. for every component with a `product_id` (**exact** string match), if the price
   differs, apply a **temporal price change** (close the open `component_prices`
   row, insert a new one — same mechanism as the manual endpoint); ids not found
   get `price_missing_at` (⚠ in the UI), while a tagged component that is not
   flagged missing shows an in-sync badge (Ⓐ);
4. commit, then **e-mail a report** to `ORDER_INBOX` when there were changes *or*
   not-found ids (reuses cake-order's iCloud SMTP creds via ESO);
5. `mark_success()` bumps `price_sync_state.last_success_at`.

Any failure raises → the Job fails → **AlertManager** (`price-sync-failed` on
`kube_job_status_failed`). The app exposes
`cake_pricing_price_sync_last_success_timestamp_seconds` on `/metrics`
([`metrics.py`](../app/metrics.py), read from the DB per scrape); `price-sync-stale`
fires when it's > 25h old. The migration seeds `last_success_at = now()` so the
staleness clock starts at deploy (no false alarm, but a never-running job still
alerts).

## 10a. Vásárlások — prices from the chef's own receipts

The árfigyelő covers a fixed basket of basic products, so most ingredients
(mascarpone, chocolate, fondant…) have no `product_id` and their prices drift.
[`routers/purchases.py`](../app/routers/purchases.py) +
[`services/purchases.py`](../app/services/purchases.py) fill that gap from
receipt exports the chef uploads. Sources: **lidl.hu** ("Nyugtáim"), parsed by
[`services/receipts_lidl.py`](../app/services/receipts_lidl.py), and **MySPAR**
receipt PDFs, parsed by [`services/receipts_spar.py`](../app/services/receipts_spar.py)
(see *SPAR* below), and **Auchan** receipt PDFs, parsed by
[`services/receipts_auchan.py`](../app/services/receipts_auchan.py) (see *Auchan*
below); all yield the shop-neutral types of
[`services/receipts.py`](../app/services/receipts.py) (which also holds the shared
PDF text layer), and further shops plug in as further `source`s.

1. **Export.** A bookmarklet (source: `static/js/lidl-export.js`, rendered as a
   `javascript:` URL) runs on lidl.hu with the chef's own login, reads lidl.hu's
   own receipt API (`/mre/api/v1/tickets`) and **downloads** a JSON file. The app
   never holds a Lidl password or token, and lidl.hu's CSP would block posting the
   data anywhere anyway. The reverse-engineered Lidl Plus *app* API was rejected:
   reCAPTCHA-guarded login, rotating refresh tokens, repeated breakage.
2. **Upload** (`POST /purchases/import`, ≤ 50 MB and ≤ 500 files in all; Lidl JSON
   and SPAR / Auchan PDFs together, told apart by content — a PDF whose header
   names Auchan is Auchan's, any other must be a MySPAR receipt). One unreadable file refuses
   the whole upload, naming it. Each receipt is parsed; the
   article lines must add up to the printed RÉSZÖSSZEG (FIZETENDŐ on 2021
   receipts) — a mismatch count is shown as a parser-drift alarm. The endpoint
   is a plain `def` (threadpool): it downloads the árfigyelő XLSX. Validated on 380
   real receipts (2021-06 → 2026-12), all of which reconcile. One
   `purchase_articles` row per article keeps the latest **shelf** price; the
   árfigyelő XLSX is fetched to flag articles it publishes (unreachable = not fatal).
   One pass over the file gives both products and prices, and a good read is kept
   for 15 minutes, since receipts arrive in bursts.
3. **Link once.** Unlinked articles are matched to components the receipts may
   price (active ingredients **without** `product_id`) by an accent/brand-blind
   matcher that knows Hungarian compounds put the head noun last and how many
   characters each shop prints of a name (`NAME_LIMITS`: Lidl 18, SPAR 24, Auchan 20). The chef confirms the component and the **pack size in
   the component's unit**; a kept prefill (the base amount) is stored as
   `pack_guessed`.
4. **Review, then one Save** (`POST /purchases/apply`, recomputed server-side):
   * price = latest purchase among the component's articles, scaled
     `shelf × base_amount / pack`, to the fillér, **only if newer** than the
     current price; ±50% jumps and guessed packs are **unticked**;
   * an article the árfigyelő publishes proposes setting `product_id` instead —
     and **rebases** the component to the feed's pack in the same temporal change,
     because the sync writes the feed's pack price against the base amount (Tojás
     per 1 egg + a 30-egg feed row = 1 759 Ft per egg otherwise). The price is the
     árfigyelő's own (`purchase_articles.arfigyelo_price`, the median stored at
     import, 0013) — never the receipt; only if the feed's rows were untrusted does
     the rebase keep the current unit price until the sync. A unit mismatch
     (component g, feed ml) is shown but not offered, and the component keeps
     receipt pricing;
   * a receipt line without a shelf price is never imported, and 0 Ft is never
     proposed;
   * a name-identified article (SPAR, Auchan) seen at two different prices on
     ONE receipt is two products sharing a cut name (`PP ORGANZA SZALAG GL` at
     299 and 269): that receipt prices neither, rather than pick one.

5. **New component from an article.** Every row's menu offers "Új alapanyag
   hozzáadása…": name (the receipt's, sentence-cased), group, unit and the pack →
   a new ingredient, already linked. If the árfigyelő publishes the article in
   that unit, it is born with the Termék azonosító and the feed's price;
   otherwise its first price is the receipt's shelf price for the pack. A search
   box (`?q=`) lists unlinked articles by name with or without a suggestion —
   the only way to reach a product no component resembles yet. Each row shows
   the chosen component's current alap mennyiség = alap ár. "elrejtés (nem
   alapanyag)" hides an article from the suggestions until it is restored under
   "Elrejtett termékek" (`POST /purchases/articles/{id}/unhide`).

**SPAR.** The MySPAR app shows a digital receipt for purchases made with the
SuperShop card, and shares each as a one-page **text** PDF ("…" → Megosztás; no
web account, no export API, no OCR needed). The chef saves them to Files /
iCloud Drive and uploads them, several at a time, through the same form; the
page shows the date of the latest SPAR purchase already imported. Learnt from
three real receipts (2025-10 → 2026-04):
* a row is `VAT-code NAME  amount`; the article lines plus the `DRS GÖNGYÖLEG`
  bottle-deposit lines (not articles) add up exactly to `Összeg`;
* **no quantity**: a multi-buy is one line with the total (`NATURAQUA ÁSV.VÍZ
  1,5L 1 194`). The deposit right after it gives the count away — 50 Ft per
  bottle, a pack's deposit names its bottles (`DRS GÖNGYÖLEG 4 DB`) — so
  `DRS GÖNGYÖLEG 300` splits the line into 6 × 199. If it does not divide evenly
  or follows no article, the receipt is unreadable;
* **no article number** — the normalised name is the `external_id` (so a renamed
  product comes back as a new article), but the name usually carries the pack
  size, which pre-fills the link form (`4*0,33L` is a multipack);
* **no shelf price** — the amount is what was paid, sale prices included, so a
  promotion can propose a lower price; the ±50% untick and the review are the
  guard, and such prices are badged "fizetett ár" (a new component created from
  one is born at that price);
* **any other row in the article block** (quantity, weight, coupon, negative
  amount — none seen yet) makes the receipt *unreadable*: none of its prices are
  imported and the count and the receipts' times are reported, so the next real sample teaches the parser
  instead of a guess pricing a multi-buy total as one piece;
* the date is local (Europe/Budapest) time; register + transaction (+ receipt
  number when printed) + time identify a receipt, so one shared twice counts once.

**The szupermarket layout.** A second register layout (the chef's 2026-10
receipt from a SPAR szupermarket; the three above came from a SPAR market) is
richer and the same loop reads it:
* column headers (`ÁFA Megnevezés`, `Menny. Me. Egységár Érték`, a dash rule)
  are skipped;
* a multi-buy is a name-only row followed by `6 DB * 239 Ft/DB  1 434`, which
  must multiply out — so the **shelf price** is printed, and a deposit's own
  quantity row must agree with the article's;
* discounts are their own rows under the article (`eC00 SZENTKIRÁLYI KEDV.
  -360`, `MYSPAR 20% JOKER`), stacked into `line.discount`, never the price;
  a discount after anything but an article is unreadable;
* `MYSPAR KUPON` rows are 1 Ft coupon markers (each usually cancelled by a −1
  discount row), not articles: kept out of the lines but in the reconciliation;
* the block ends at `ÖSSZESEN:` (not `Összeg:`), and the date sits on the card
  terminal's `TID:` row.
Its prices are shelf prices, so they carry NO "fizetett ár" badge: the badge is
per article (`purchase_articles.paid_price`, 0014), set from the receipt its
latest price came from (`Receipt.paid_prices`: true only for the older SPAR
layout). A newer shelf price clears it. 0014 marked every SPAR article imported
before it as paid (the parser refused the other layout until then), and the
backup importer does the same for a pre-0014 bundle.
The PDF is parsed with `pypdf` under bounds (≤ 2 MB, ≤ 10 pages — Auchan's run
to 2-3 — unencrypted; any pypdf error is a 422). Tests build an INVENTED receipt
into a PDF with WeasyPrint — no real receipt is in the repo.

**Auchan.** The Auchan app gives a receipt PDF for purchases made with the
Bizalomkártya (a text PDF again, 2-3 pages: the article block may break across a
page, the last page is often blank). Learnt from three real receipts (2026-10 →
2026-11, one store). The register layout is the SPAR szupermarket's, so the
prices are **shelf** prices (no "fizetett ár" badge):
* `ÁFA MEGNEVEZÉS` / `MENNYISÉG * EGYSÉGÁR ÉRTÉK` / dash rules are headers; a
  quantity of 1 is not printed, more is `3 db * 914 Ft/db  2 742` under a
  name-only row (it must multiply out); the block ends at `ÖSSZESEN:`;
* discounts are rows under their article: `eC00 … -n` (Bizalompont kedvezmény,
  Bizalom bónusz kedv., a multi-buy promotion) lowers `line.discount`, and
  `fC00 Bizalompont kedvezmény  1` — positive, seen once — takes back a rounded
  loyalty-point forint (all three receipts reconcile only that way);
* `VISSZAVALTASI DIJ` is the bottle deposit: not an article, and never a
  multi-buy count — Auchan prints quantities, so a 4-pack's 200 Ft after a
  single line is just its bottles;
* names are cut at **20** characters, so different products share one (above);
* the shop is recognised by the word "Auchan" in the header, never the city:
  every store is the one `source = "auchan"` (article names are chain-wide).
  The store NUMBER (`Üzlet: 023`) + register + `NYUGTASZÁM` + time make the
  ticket id, so two stores' identical register numbers never merge;
* a weight row (`kg`), a negative article amount, a discount after a deposit,
  or any other unseen row makes the receipt *unreadable*, as at SPAR.

**One-tap share from the iPhone.** `POST /api/purchases/receipts` takes ONE
MySPAR or Auchan PDF as the raw request body, so an iOS Shortcut in the share sheet
(MySPAR → "…" → Megosztás → the Shortcut) imports it with no save-to-Files and
no upload page. A Shortcut carries no browser session, so — like the `.ics`
feed — the endpoint is **token-gated in the app** (`Authorization: Bearer
RECEIPTS_TOKEN`; empty token ⇒ 503, wrong ⇒ 401) and its IngressRoute rule
(`pathPrefix: /api/purchases/receipts`, priority 20) **skips Authentik**. The
token can do nothing but import receipts; an Authentik app password would have
opened the whole app. Same parser, same bounds (the 2 MB cap is enforced on the
streamed body, so a chunked request cannot run past it), same `import_receipts`;
it COMMITS before answering, in plain Hungarian text the Shortcut shows as-is
(counts, unreadable receipts, árfigyelő unreachable). Price changes still wait
for the chef's review on `/purchases`. Chef-facing setup:
[`docs/spar-parancs.md`](spar-parancs.md).

Suggestions score each unlinked article only against components sharing a
3-letter word fragment with it (`link_suggestions`): all-pairs scoring took 10 s
per page view on a full history, and the pairs it skips were all false matches.

## 11. Deployment topology

- **Image**: multi-arch `python:3.15-slim-trixie` (the uv builder stage uses the
  same Python image), `python -m app.serve` on `:8000` and `:8001`. Built and released
  automatically when a merged PR changes the image contents.
- **k3s / ArgoCD** (`apps/cake-pricing/install/`): Deployment, Service, Traefik
  IngressRoute **behind Authentik forward-auth** (internal host, no public
  tunnel), plus the price-sync **CronJob** and its SMTP ExternalSecret. `readyz`
  runs `SELECT 1` and answers 503 without the database, which gates traffic;
  `healthz` (liveness) deliberately does not ask.
- **Who can reach the app inside the cluster.** The app has no login of its own;
  Authentik sits at the ingress, so a pod that talks to the Service directly skips
  it. A **NetworkPolicy** (`charts/cake-pricing/templates/networkpolicy.yaml` in
  homelab-charts) therefore admits only:

  | Port | Serves | Admitted pods |
  |---|---|---|
  | `:8000` | the whole app | Traefik, Prometheus |
  | `:8001` | `POST /api/intake/offers`, nothing else | cake-order |

  A NetworkPolicy cannot tell paths apart, hence the second port: cake-order faces
  the internet and must not be able to open the export or a backup restore. One
  process serves both ([`app/serve.py`](../app/serve.py)): it looks at the port of
  the socket that accepted the connection (never the Host header) and answers 404
  on `:8001` to anything but the exact intake call. **Every other pod is refused**,
  so a new in-cluster client (a dashboard widget, a script) needs its own rule.
  The policy covers incoming traffic only: the migrate Job and the price sync reach
  Postgres, the árfigyelő CDN and SMTP freely. Kubelet probes come from the pod's
  own node, which is always admitted; so is any host-network pod on that node.
- **Postgres**: a shared CloudNativePG cluster with a managed role and the **C
  locale** (CI and the documented dev container match it, see §12); creds via
  External Secrets Operator (1Password). Alembic migrations run on deploy.
- **CI parity** with cake-order (Postgres service + `alembic upgrade head`), plus
  Playwright Chromium for the browser tests.

## 12. Gotchas & conventions

- **Python 3.14 target.** `except A, B:` without parens is valid (PEP 758); ruff
  removing the parens is correct.
- **Cost is never a column.** If you need cost anywhere, query `v_offer_cost` /
  use `pricing.py` — do not add a stored cost.
- **`entry_date` is immutable** and is the pricing anchor; external drafts stay
  NULL-priced until first save.
- **Append-only tables** (`component_prices`, `stock_movements`) are never updated
  in place — correct by adding a new row (a new price window, a correction
  movement). The price-sync job uses the SAME temporal mechanism.
- **Hungarian numbers** — amount/price inputs are `type=text inputmode=decimal`,
  parsed in `_helpers.py`: comma decimals, space or dot thousands. **`money_hu()`**
  for forints, where `45.000` is forty-five thousand (money has two decimals at
  most); **`decimal_hu()`** for quantities, where `1.125` is what the form itself
  printed. Both refuse NaN, Infinity, exponents and anything a column cannot hold.
  `parseHu(raw, money)` in `offer-form.js` mirrors them and the shared case table in
  `tests/test_hungarian_numbers.py` runs against both; `parseFloat` read "45 000" as
  45, which turned a 45 000 Ft offer into 31 Ft when a candle was added.
- **Accented text in SQL** — production has the C locale: `lower('Á')` is still `Á`
  and `ORDER BY name` puts Ágnes after Zoltán. Search with `hu_contains()`, sort with
  `hu_order()` (`services/hungarian.py`, ICU collation `hu-x-icu`); a list sorted in
  Python takes its order from `purchases.name_positions()`.
- **Backup import is all-or-nothing** — it replaces the whole database, so
  `portability._checked_tables` refuses a bundle without every one of
  `REQUIRED_TABLES` before anything is deleted, any later error rolls back, and the
  page asks for confirmation. Tables added later are optional (older backups).
- **Cross-site writes are refused** (`main.refuse_cross_site_writes`): the Authentik
  session is a cookie, so any other web page could otherwise post a form here. It
  looks at `Sec-Fetch-Site`, else `Origin`; `/api/` is exempt because it takes a
  bearer token, never the cookie.
- **Machines use tokens, humans use Authentik** — the `.ics` feed (and any future
  machine endpoint) is token-gated in the app AND given an Authentik-free
  IngressRoute rule; never expose customer data on such a path without the token.
- **Testing**: DB tests skip without `DATABASE_URL`; browser tests need Chromium
  and are `-k "not browser"`. Under load use `.venv/bin/python -m pytest`; if
  mypy's cache errors, `mypy --no-incremental --cache-dir=/dev/null`.
