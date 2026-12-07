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
  const pad = (n) => String(n).padStart(2, '0');
  const fallback = new Date(Date.now() - 90 * 864e5).toISOString().slice(0, 10);
  let since = null;
  let answer = fallback;
  while (since === null) {
    answer = prompt(__SINCE__, answer);
    if (answer === null) return;
    /* Hungarian "2026.11.01." and "2026-11-1" both mean the same day. */
    const m = /^\s*(\d{4})\D+(\d{1,2})\D+(\d{1,2})\D*$/.exec(answer);
    if (m && +m[2] >= 1 && +m[2] <= 12 && +m[3] >= 1 && +m[3] <= 31) {
      since = m[1] + '-' + pad(m[2]) + '-' + pad(m[3]);
    } else {
      alert(__BAD_DATE__);
    }
  }
  const getJson = async (url) => {
    const r = await fetch(url, { credentials: 'include' });
    if (!r.ok) throw new Error('HTTP ' + r.status);
    return r.json();
  };
  const api = '/mre/api/v1/tickets';
  const out = [];
  try {
    let page = 1;
    let done = false;
    while (!done) {
      const list = await getJson(api + '?country=HU&page=' + page);
      if (!list.items || !list.items.length) break;
      for (const s of list.items) {
        if (String(s.date).slice(0, 10) < since) { done = true; break; }
        const x = await getJson(api + '/' + encodeURIComponent(s.id) + '?country=HU&languageCode=hu-HU');
        out.push({ id: s.id, date: s.date, htmlPrintedReceipt: (x.ticket || {}).htmlPrintedReceipt || '' });
      }
      page++;
    }
  } catch (err) {
    /* A half export would look complete: nothing is downloaded, the chef is told. */
    alert(__FAILED__ + ' (' + err.message + ')');
    return;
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
