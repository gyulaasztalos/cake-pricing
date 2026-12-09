# SPAR blokk egy koppintással — iPhone Parancs beállítása

Ezzel a Parancs-csal (Shortcuts) a MySPAR appban megnyitott blokkot egyenesen a
torta-árazóba küldöd: nem kell a Fájlokba / iCloud Drive-ba menteni, és nem kell
a Vásárlások oldalon feltölteni. Az árváltozásokat ugyanúgy a **Vásárlások**
oldalon hagyod jóvá, mint eddig.

> A telefon csak **otthoni Wi-Fi-n vagy VPN-en** éri el az alkalmazást — máshol a
> Parancs nem fog tudni kapcsolódni. Ilyenkor küldd el később újra; ugyanaz a blokk
> kétszer elküldve sem okoz gondot.

## Amire szükséged lesz

- **A cím**: az alkalmazás címe, amit a böngészőben is használsz (pl. a Vásárlások
  oldal címsorából a `https://…` rész a `/purchases` előttig), a végére írva:
  `/api/purchases/receipts`.
  Például: `https://<alkalmazás címe>/api/purchases/receipts`
- **A kulcs (token)**: a 1Password `cake-pricing-app` elemében a `receipts_token`
  mező értéke. Ez jelszó: ne küldd el senkinek, és a kész Parancsot se oszd meg
  (a megosztott Parancsban benne maradna).

## Beállítás (egyszer kell)

A gombok neve iOS-verziótól függően kicsit eltérhet; zárójelben az angol név.

1. Nyisd meg a **Parancsok** (Shortcuts) appot, és koppints a jobb felső **+**
   gombra.
2. Fent koppints a Parancs nevére, és nevezd el pl. **„SPAR blokk → Torta”**.
3. Koppints a **ⓘ** (Részletek / Details) gombra, kapcsold be a **Megjelenítés a
   Megosztási menüben** (Show in Share Sheet) kapcsolót, majd **Kész**.
4. A Parancs tetején megjelenik egy sor: „Fogadás *Bármi* innen: *Megosztási
   menü*” (Receive *Any* input from *Share Sheet*). Koppints a **Bármi** szóra,
   kapcsolj ki mindent, csak a **PDF-ek** (PDFs) maradjon bekapcsolva.
   Ugyanebben a sorban a „Ha nincs bemenet” (If there's no input) legyen
   **Leállítás** (Stop and Respond / Stop).
5. Koppints a **Művelet hozzáadása** (Add Action) gombra, keresd meg az
   **URL tartalmának lekérése** (Get Contents of URL) műveletet, és add hozzá.
6. Az **URL** helyére írd be a fenti címet
   (`https://…/api/purchases/receipts`).
7. Koppints a művelet **›** nyilára, hogy kinyíljanak a beállításai:
   - **Metódus** (Method): **POST**
   - **Fejlécek** (Headers) → **Új fejléc hozzáadása** (Add new header):
     - Kulcs (Key): `Authorization`
     - Szöveg (Text): `Bearer ` és utána a kulcs — a `Bearer` szó után **egy
       szóköz**, például `Bearer abc123…`
   - **Kérés törzse** (Request Body): **Fájl** (File), majd a **Fájl** mezőbe
     koppintva válaszd a **Parancs bemenete** (Shortcut Input) változót.
8. Adj hozzá még egy műveletet: **Eredmény megjelenítése** (Show Result). Ha nem
   tölti ki magától, a szövegébe válaszd az **URL tartalma** (Contents of URL)
   változót.
9. Koppints a **Kész** gombra. A Parancs kész.

## Használat (minden blokknál)

1. A **MySPAR** appban nyisd meg a blokkot.
2. Koppints a **…** gombra, majd **Megosztás**.
3. A megosztási menüben válaszd a **„SPAR blokk → Torta”** Parancsot.
4. Pár másodperc múlva megjelenik az eredmény, például:
   > 1 nyugta beolvasva: 2 új termék, 3 frissített ár.
   > Az új árakat a Vásárlások oldalon hagyhatod jóvá.

Ha több blokkot akarsz egyszerre átküldeni, azt továbbra is a Vásárlások oldalon
teheted meg (több PDF feltöltése egyszerre).

### Auchan nyugta

Ugyanez a Parancs az **Auchan** nyugta PDF-jét is beküldi: ha az Auchan appban a
nyugtát PDF-ként megosztod, a megosztási menüben válaszd ugyanezt a Parancsot. Ha
az app csak menteni engedi, mentsd a Fájlokba, és töltsd fel a Vásárlások oldalon.

## Ha valami nem működik

| Amit a Parancs mutat | Mit jelent | Mit tegyél |
| --- | --- | --- |
| Nem sikerült kapcsolódni / időtúllépés | A telefon nincs az otthoni hálózaton vagy VPN-en | Kapcsolódj, és küldd el újra |
| `invalid token` | A kulcs hibás vagy hiányzik | Ellenőrizd a 7. lépés fejlécét: `Authorization`, és az értéke `Bearer ` + kulcs (egy szóközzel) |
| `receipt upload disabled` | A szerveren nincs beállítva a kulcs | Szólj a fejlesztőnek |
| „ez nem MySPAR vagy Auchan nyugta (PDF)” | Nem a MySPAR blokk / Auchan nyugta PDF-je érkezett | A MySPAR appból, a blokknál a **…** → **Megosztás** útvonalon küldd (Auchan: a nyugta PDF-jét) |
| „A fájl túl nagy” | Nem nyugta (egy blokk kb. 25 KB) | Mint fent |
| „…olyan sor volt, amit az alkalmazás még nem ismer…” | A blokkon ismeretlen sor van (pl. kupon), ebből nem vett át árat | Mentsd el a PDF-et, és küldd el a fejlesztőnek |
| „Az árfigyelő most nem elérhető…” | A blokk bekerült, csak az árfigyelő nem válaszolt | Semmi teendő |
