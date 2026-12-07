/* Bookmarklet source: the "Lidl nyugták letöltése" button on the Vásárlások page.
 *
 * The chef drags it to the bookmarks bar once and clicks it on lidl.hu's
 * "Nyugtáim" page. It runs ON lidl.hu with the chef's own login, reads lidl.hu's
 * own receipt API (the one its receipt page uses) and only DOWNLOADS a file —
 * lidl.hu's content-security policy would block sending it anywhere else anyway.
 * The file carries id, date and the printed receipt only (no totals, no store).
 *
 * app/routers/purchases.py turns this into a javascript: URL; the __X__
 * placeholders become JSON string literals from the i18n catalog. Keep it free
 * of // comments: the URL is one line.
 */
(async () => {
  if (!/(^|\.)lidl\.hu$/.test(location.hostname)) { alert(__WRONG_SITE__); return; }
  const fallback = new Date(Date.now() - 90 * 864e5).toISOString().slice(0, 10);
  const since = prompt(__SINCE__, fallback);
  if (!since) return;
  const api = '/mre/api/v1/tickets';
  const out = [];
  let page = 1;
  let done = false;
  while (!done) {
    const r = await fetch(api + '?country=HU&page=' + page, { credentials: 'include' });
    if (!r.ok) { alert(__FAILED__ + ' (' + r.status + ')'); return; }
    const list = await r.json();
    if (!list.items || !list.items.length) break;
    for (const s of list.items) {
      if (String(s.date).slice(0, 10) < since) { done = true; break; }
      const url = api + '/' + encodeURIComponent(s.id) + '?country=HU&languageCode=hu-HU';
      const x = await (await fetch(url, { credentials: 'include' })).json();
      out.push({ id: s.id, date: s.date, htmlPrintedReceipt: (x.ticket || {}).htmlPrintedReceipt || '' });
    }
    page++;
  }
  const blob = new Blob(
    [JSON.stringify({ source: 'lidl.hu', exported_at: new Date().toISOString(), since: since, tickets: out })],
    { type: 'application/json' },
  );
  const a = document.createElement('a');
  a.href = URL.createObjectURL(blob);
  a.download = 'lidl-nyugtak-' + since + '.json';
  document.body.appendChild(a);
  a.click();
  a.remove();
  alert(out.length + ' ' + __DONE__);
})();
