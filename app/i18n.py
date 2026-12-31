"""Minimal i18n layer — externalized UI strings from day one (§5).

Deliberately dependency-free: a per-locale dict + a `t(key)` lookup. All
user-facing text goes through `t()` / the Jinja `t` global, so adding a second
language later is just adding another catalog (no template changes). Can be
swapped for gettext/Babel without touching call sites.
"""

from __future__ import annotations

from app.config import settings

# Hungarian catalog. Keys are dotted, stable identifiers (never shown raw).
HU: dict[str, str] = {
    # app / nav
    "app.title": "Torta árazó",
    "nav.offers": "Ajánlatok",
    "nav.customers": "Ügyfelek",
    "nav.components": "Összetevők",
    "nav.groups": "Csoportok",
    "nav.recipes": "Receptek",
    "nav.inventory": "Készlet",
    "nav.calendar": "Naptár",
    "nav.stats": "Statisztika",
    "nav.settings": "Beállítások",
    "nav.purchases": "Vásárlások",
    # generic actions
    "action.new": "Új",
    "action.save": "Mentés",
    "action.cancel": "Mégse",
    "action.edit": "Szerkesztés",
    "action.copy": "Másolás",
    "action.delete": "Törlés",
    "action.add": "Hozzáadás",
    "action.search": "Keresés",
    "action.confirm": "Megerősít",
    "common.yes": "Igen",
    "common.no": "Nem",
    "common.none": "—",
    "common.active": "aktív",
    "common.inactive": "inaktív",
    "common.currency": "Ft",
    "confirm.delete.title": "Biztosan törli?",
    # purchases (Vásárlások): receipt import → component prices
    "purchases.title": "Vásárlások",
    "purchases.import": "Nyugták importálása (Lidl, SPAR, Auchan)",
    "purchases.lidl": "Lidl — a lidl.hu-ról, könyvjelzővel",
    "purchases.spar": "SPAR — a MySPAR alkalmazásból, nyugtánként egy PDF",
    "purchases.spar_share": (
        "A MySPAR appban nyisd meg a blokkot, a jobb felső „…” menüben válaszd a "
        "Megosztást, és mentsd a Fájlokba (pl. iCloud Drive)."
    ),
    "purchases.spar_hint": (
        "A SPAR blokk a kifizetett árat mutatja (akciós árat is), ezért a nagy "
        "árváltozásokat a mentés előtt érdemes megnézni."
    ),
    "purchases.auchan": "Auchan — az Auchan alkalmazásból, nyugtánként egy PDF",
    "purchases.auchan_share": (
        "Az Auchan appban nyisd meg a vásárlás nyugtáját, és a PDF-et mentsd a "
        "Fájlokba (pl. iCloud Drive) vagy küldd el a Parancs-csal, mint a SPAR blokkot."
    ),
    "purchases.step_bookmark": "Egyszer: húzd ezt a gombot a böngésző könyvjelzősávjára:",
    "purchases.bm_name": "Lidl nyugták letöltése",
    "purchases.bm_drag": (
        "Ezt a gombot a könyvjelzősávra kell húzni, majd a lidl.hu Nyugtáim oldalán megnyomni."
    ),
    "purchases.step_open": "Lépj be a lidl.hu-n, és nyisd meg a Nyugtáim oldalt:",
    "purchases.step_click": (
        "Kattints a könyvjelzőre, add meg, melyik naptól kellenek a nyugták, és mentsd a fájlt."
    ),
    "purchases.latest": "legutóbbi importált vásárlás",
    "purchases.step_upload": (
        "Töltsd fel ide a fájlokat — a Lidl-fájlt és a SPAR / Auchan PDF-eket akár egyszerre is:"
    ),
    "purchases.upload": "Feltöltés",
    "purchases.bad_file": (
        "Nem sikerült beolvasni: ez nem a Lidl könyvjelzővel letöltött fájl és nem "
        "MySPAR vagy Auchan nyugta (PDF). Semmi nem került importálásra."
    ),
    "purchases.imported": "%s nyugta beolvasva: %s új termék, %s frissített ár.",
    "purchases.unreconciled": (
        "%s nyugta sorai nem adják ki a részösszeget — a bolt formátuma változhatott, "
        "ezeknél az árakat érdemes ellenőrizni."
    ),
    "purchases.unreadable": (
        "%s nyugtán olyan sor volt, amit az alkalmazás még nem ismer (pl. mérlegelt "
        "áru vagy kupon) — ezekből nem vettünk át árat: %s. Ezeket a PDF-eket küldd "
        "el a fejlesztőnek, hogy a beolvasás megtanulja őket."
    ),
    "purchases.paid_price": "fizetett ár",
    "purchases.paid_price_hint": (
        "A SPAR blokk nem a polci árat mutatja, hanem a kifizetettet — ez akciós ár is "
        "lehet. Új alapanyagnál ez lesz a kezdő ár, ezért ellenőrizd."
    ),
    "purchases.feed_unavailable": (
        "Az árfigyelő most nem elérhető, ezért nem derült ki, mely termékeket frissíti "
        "automatikusan. A következő importnál újra megnézzük."
    ),
    "purchases.api_bad_file": (
        "Nem sikerült beolvasni: ez nem MySPAR vagy Auchan nyugta (PDF). Semmi nem "
        "került importálásra."
    ),
    "purchases.api_too_large": (
        "A fájl túl nagy egy nyugtához (legfeljebb 2 MB). Semmi nem került importálásra."
    ),
    "purchases.api_review": "Az új árakat a Vásárlások oldalon hagyhatod jóvá.",
    "purchases.applied": "%s ár módosítva, %s összetevő átadva az árfigyelőnek.",
    "purchases.proposals": "Árváltozások",
    "purchases.no_proposals": "Nincs új ár: minden összerendelt összetevő ára naprakész.",
    "purchases.set_id": "az árfigyelő is közli — Termék azonosító beállítása:",
    "purchases.match_found": "Az árfigyelőben hasonló nevű termék is van ennél a boltnál:",
    "purchases.match_label": "Árfigyelő termék: %s",
    "purchases.match_none": "— egyik sem (marad a nyugtás ár) —",
    "purchases.match_scaled": "(a mostani egységárral)",
    "purchases.match_hint": (
        "Az ár az árfigyelő láncok közti középára a termék kiszerelésére. A választott "
        "termék azonosítója az összetevőé lesz, onnantól az árfigyelő frissíti; a "
        "nyugtás árat ilyenkor nem menti"
    ),
    "purchases.suspicious": "±50% felett",
    "purchases.guessed": "feltételezett kiszerelés",
    "purchases.guessed_hint": (
        "A kiszerelés az összetevő alap mennyisége volt, nem a valódi kiszerelés. "
        "Javítsd az Összerendeléseknél (Mentés), és utána bejelölhető."
    ),
    "purchases.rebase_feed": (
        "az alap %s lesz, %s áron (az árfigyelő ára); onnantól az árfigyelő frissíti"
    ),
    "purchases.rebase": (
        "az alap %s lesz, %s áron (a mostani egységárral); onnantól az árfigyelő frissíti"
    ),
    "purchases.rebase_unusable": (
        "Nem adható át: az árfigyelő kiszerelése (%s) nem az összetevő egységében (%s) "
        "van, így az árfigyelő ára rossz mennyiségre vonatkozna."
    ),
    "purchases.suspicious_hint": (
        "Több mint 50%-os változás — ellenőrizd a kiszerelést, mielőtt bejelölöd."
    ),
    "purchases.pack": "Kiszerelés",
    "purchases.pack_guess": "feltételezés: az összetevő alap mennyisége — ellenőrizd",
    "purchases.apply": "Kijelöltek mentése",
    "purchases.link_title": "Új összerendelések",
    "purchases.link_hint": (
        "Egyszer kell megadni, melyik vásárolt termék melyik összetevő, és mekkora "
        "a kiszerelése az összetevő egységében (pl. 250 g). Csak azok az összetevők "
        "választhatók, amelyeket nem az árfigyelő frissít."
    ),
    "purchases.in_feed_hint": (
        "Az árfigyelő is közli ezt a terméket: az összetevő onnan frissül majd."
    ),
    "purchases.component": "Összetevő",
    "purchases.choose": "— nem rendelem össze —",
    "purchases.linked": "%s összerendelés mentve.",
    "purchases.skipped": "%s sor kimaradt, mert nem volt megadva érvényes kiszerelés.",
    "purchases.other_component": "Másik összetevő…",
    "purchases.ignore": "elrejtés (nem alapanyag)",
    "purchases.ignore_hint": (
        "Ez a termék nem kell (pl. mosogatószer): mentés után soha többé nem jelenik "
        "meg a javaslatok között. Ha csak most nem akarod összerendelni, hagyd üresen."
    ),
    "purchases.hidden": "Elrejtett termékek",
    "purchases.hidden_hint": (
        "Amit „elrejtés (nem alapanyag)” jelöléssel mentettél. A visszaállított termék "
        "újra megjelenik a javaslatok között, ha hasonlít egy összetevőre, és a "
        "keresésben mindenképp."
    ),
    "purchases.unhide": "Visszaállítás",
    "purchases.hidden_count": "%s termék elrejtve; visszaállítani itt lehet:",
    "purchases.unhidden": "A termék visszaállítva: újra összerendelhető.",
    "purchases.no_hidden": "Nincs elrejtett termék.",
    "purchases.new_component": "Új alapanyag hozzáadása…",
    "purchases.current_price": "Jelenleg:",
    "purchases.no_price": "még nincs ára",
    "purchases.new_name": "Az új alapanyag neve",
    "purchases.choose_group": "— válassz csoportot —",
    "purchases.new_hint": (
        "Mentéskor létrejön az összetevő, ára a nyugta szerinti polcár a megadott kiszerelésre."
    ),
    "purchases.new_hint_feed": (
        "Az árfigyelő is közli ezt a terméket: ha az egység egyezik, az összetevő "
        "Termék azonosítót kap, és az árfigyelő ára szerint frissül."
    ),
    "purchases.created": "%s új alapanyag létrehozva.",
    "purchases.search_placeholder": "Keresés a vásárolt termékek között (pl. kókusztej)",
    "purchases.search_hint": (
        "A találatok között azok is ott vannak, amelyekhez még nincs hasonló összetevő."
    ),
    "purchases.search_clear": "Vissza a javaslatokhoz",
    "purchases.no_search_results": "Nincs ilyen, még összerendeletlen termék.",
    "purchases.save_links": "Összerendelések mentése",
    "purchases.no_suggestions": "Nincs több javaslat.",
    "purchases.more_suggestions": "Gyengébb egyezések mutatása",
    "purchases.fewer_suggestions": "Csak az erős egyezések",
    "purchases.links": "Összerendelések",
    "purchases.no_links": "Még nincs összerendelt termék.",
    "purchases.unlink": "Összerendelés törlése",
    "purchases.bm_wrong_site": (
        "Ezt a lidl.hu Nyugtáim oldalán kell megnyomni (www.lidl.hu/mre/purchase-history)."
    ),
    "purchases.bm_since": "Nyugták ettől a naptól (pl. 2026.11.01.):",
    "purchases.bm_bad_date": "Ezt nem értem dátumnak. Így add meg: 2026.11.01.",
    "purchases.per_kg": "/ kg",
    "purchases.bm_failed": (
        "Nem sikerült a nyugták lekérése, ezért nem töltöttem le semmit — "
        "be vagy jelentkezve a lidl.hu-n? Próbáld újra"
    ),
    "purchases.bm_done": "nyugta letöltve. Töltsd fel a fájlt a Vásárlások oldalon.",
    # groups
    "groups.title": "Csoportok",
    "groups.new": "Új csoport",
    "groups.name": "Név",
    "groups.name_protected": (
        "Ez a csoport nem nevezhető át: az árazás és a statisztika a neve alapján találja meg."
    ),
    "groups.name_taken": "Már van ilyen nevű csoport.",
    "groups.name_empty": "Adj meg egy nevet.",
    "groups.sort_order": "Sorrend",
    # components
    "components.title": "Összetevők",
    "components.new": "Új összetevő",
    "components.name": "Név",
    "components.group": "Csoport",
    "components.unit": "Egység",
    "components.type": "Típus",
    "components.type.ingredient": "Alapanyag",
    "components.type.service": "Szolgáltatás",
    "components.type.stock_item": "Készletcikk",
    "components.active": "Aktív",
    "components.notes": "Megjegyzés",
    "components.only_active": "Csak aktív",
    "components.current_price": "Aktuális ár",
    "components.price_change": "Ár módosítása",
    "components.price_history": "Ártörténet",
    "components.base_amount": "Alap mennyiség",
    "components.base_price": "Alap ár",
    "components.effective": "érvényes",
    "components.now": "most",
    "components.in_new_offers": "Minden új ajánlathoz hozzáadva (pl. munkadíj)",
    "components.display_name": "Megjelenítési név",
    "components.display_name_hint": (
        "Ez kerül a címkére és a gyártmánylapra, pontosan így (pl. Nutella). "
        "Üresen a név jelenik meg, kisbetűvel."
    ),
    "components.allergen": "Allergén",
    "components.allergen_short": "Allergén",
    "components.sub_ingredients": "Összetevői (összetett alapanyagnál)",
    "components.sub_ingredients_placeholder": "pl. tejszín, víz, vaj, stabilizátor (E407)",
    "components.sub_ingredients_hint": (
        "A gyártói címke összetevői, sima szövegként; a címkén zárójelben jelenik meg. "
        "Az allergéneket az app magától kiemeli."
    ),
    "components.allergen_hint": (
        "Csak akkor kell, ha a név allergén, de az előnézet nem emeli ki. Az összetevők "
        "között ugyanerre: ==szó==."
    ),
    "components.label_preview": "Így jelenik meg a címkén:",
    "components.label_unclear": (
        "Nem derül ki, miből készült: {words}. Nézd meg a gyártói címkén, és írd be "
        "(pl. szójalecitin, búzaliszt)."
    ),
    "components.product_id": "Termék azonosító",
    "components.product_id_hint": "az árfigyelő termékkódja (opcionális)",
    "components.price_missing": (
        "A termékazonosító nem található a legutóbbi árfigyelő fájlban — az ár nem frissült."
    ),
    "components.price_missing_short": "ár nem található",
    "components.price_synced": (
        "A termékazonosító megtalálható a legutóbbi árfigyelő fájlban — az ár szinkronban van."
    ),
    "components.price_synced_short": "ár szinkronban",
    # customers
    "customers.title": "Ügyfelek",
    "customers.new": "Új ügyfél",
    "customers.name": "Név",
    "customers.contact": "Elérhetőség",
    "customers.notes": "Megjegyzés",
    "customers.order_count": "rendelés",
    "customers.past_orders": "Korábbi rendelések",
    "customers.anonymize": "Névtelenítés",
    "customers.confirm_anonymize": (
        "Az ügyfél adatai névtelenítve lesznek (a rendelések megmaradnak)."
    ),
    # offers
    "offers.title": "Ajánlatok",
    "offers.new": "Új ajánlat",
    "offers.edit": "Ajánlat szerkesztése",
    "offers.customer": "Ügyfél",
    "offers.theme": "Téma",
    "offers.sponge": "Piskóta",
    "offers.flavor": "Íz",
    "offers.due_date": "Határidő",
    "offers.entry_date": "Létrehozva",
    "offers.entry_date_hint": "nem módosítható — árazás dátuma",
    "offers.external": "külső ajánlatkérés",
    "offers.notes": "Megjegyzés",
    "offers.notes_from_customer": "az ügyfél leírása",
    "offers.unpriced": "árazatlan",
    "offers.request_date": "Beérkezett",
    "offers.entry_date_unset": "az első mentéskor rögzül",
    "offers.status": "Státusz",
    "offers.year": "Év",
    "offers.year_hint": "A lezárt rendeléseket szűri; a nyitottak mindig látszanak.",
    "offers.sort_desc": "Legkésőbbi elöl",
    "offers.sort_desc_hint": "Alapértelmezés: a legközelebbi határidő van elöl.",
    "offers.status.draft": "Vázlat",
    "offers.status.sent": "Elküldve",
    "offers.status.accepted": "Elfogadva",
    "offers.status.deposit": "Előlegezve",
    "offers.status.rejected": "Elutasítva",
    "offers.status.done": "Kész",
    "offers.status.cancelled": "Lemondás",
    "offers.core_data": "Alapadatok",
    "offers.items": "Tételek",
    "offers.add_recipe": "Recept hozzáadása",
    "offers.save_as_recipe": "Mentés receptként",
    "offers.copy": "Ajánlat másolása",
    "offers.add_component": "Összetevő hozzáadása",
    "offers.calculated_price": "Számított ár",
    "offers.final_price": "Végleges ár",
    "offers.paid": "Fizetve",
    "offers.underpaid": "A fizetett összeg kevesebb a végleges árnál!",
    "offers.paid_hint": "A lenti fizetések összege — nem szerkeszthető",
    "offers.payments": "Fizetés",
    "offers.add_payment": "Fizetés hozzáadása",
    "payment.transfer": "Utalás",
    "payment.cash": "Készpénz",
    "payment.revolut": "Revolut",
    "offers.profit_pct": "Nyereség %",
    "offers.profit_pct_hint": "az üzleti nyereség a költségekre rátéve",
    "offers.anchored": (
        "Ez az érték rögzített — a másik ehhez igazodik, ha az összetevők változnak."
    ),
    "offers.suggested_price": "Javasolt ár",
    "offers.portions": "Szeletek száma",
    "offers.portions_short": "{n} szeletes",
    "offers.per_portion": "{price} / szelet",
    "offers.subtotal": "részösszeg",
    "offers.new_component_option": "[Új összetevő…]",
    "offers.new_customer_option": "[Új ügyfél…]",
    "offers.stock_warning": "készlet",
    "offers.price_fallback": (
        "Erre az ajánlatra nem volt érvényes ár — a legkorábbi ismert árral számolva."
    ),
    "offers.price_none": ("Ehhez az összetevőhöz nincs rögzített ár — a tétel 0 Ft-tal szerepel!"),
    # recipes (saved line sets — "Receptek")
    "recipes.title": "Receptek",
    "recipes.new": "Új recept",
    "recipes.name": "Név",
    "recipes.notes": "Megjegyzés",
    "recipes.item_count": "tétel",
    "recipes.save_empty": "Nincs menthető tétel — az Alap csoport nem kerül a receptbe.",
    # inventory
    "inventory.title": "Készlet",
    "inventory.receive": "Bevételezés",
    "inventory.on_hand": "Készleten",
    "inventory.state": "Állapot",
    "inventory.low": "fogyóban",
    "inventory.empty": "elfogyott",
    "inventory.movements": "Mozgások",
    "inventory.only_low": "Csak fogyóban",
    "inventory.reason.delivery": "Bevételezés",
    "inventory.reason.order": "Rendelés",
    "inventory.reason.correction": "Korrekció",
    "inventory.qty": "Mennyiség",
    "inventory.stock_value": "Készletérték",
    "inventory.total_value": "Összesen",
    # settings
    "settings.title": "Beállítások",
    "settings.export": "Adatmentés (Export)",
    "settings.import": "Visszatöltés (Import)",
    "settings.export_hint": "A teljes adatbázis letöltése egy fájlba (JSON).",
    "settings.import_hint": (
        "Korábban exportált fájl visszatöltése. A jelenlegi adatok helyére kerül."
    ),
    "settings.import_confirm": (
        "A visszatöltés TÖRLI az összes jelenlegi adatot (ügyfelek, ajánlatok, árak, "
        "készlet), és a fájl tartalmát teszi a helyére. Biztosan folytatod?"
    ),
    "settings.import_done": "A mentés visszatöltve.",
    "settings.import_error": (
        "Ez a fájl nem teljes vagy nem olvasható mentés, ezért nem töltöttük vissza. "
        "A meglévő adatokból semmi nem változott."
    ),
    "settings.pricing": "Árazás",
    "settings.default_profit_pct": "Alapértelmezett nyereség %",
    "settings.default_profit_pct_hint": (
        "Az új ajánlatokon előre kitöltött üzleti nyereség. A meglévő ajánlatokat nem módosítja."
    ),
    "settings.documents": "Címke és gyártmánylap",
    "settings.documents_hint": (
        "Az ajánlat alján lévő „Címke generálása” és „Gyártmánylap generálása” gomb "
        "ezekből a sablonokból készít PDF-et. Csak az Alapanyag típusú összetevők "
        "kerülnek bele, mennyiség szerint csökkenő sorrendben (g és ml egyenrangú, "
        "a db-os tétel 1 g-nak számít). Az Extra csoport egyikre sem kerül rá."
    ),
    "settings.label_size": "Címke mérete",
    "settings.label_width_mm": "Szélesség (mm)",
    "settings.label_height_mm": "Magasság (mm)",
    "settings.label_size_error": "{lo} és {hi} mm közötti egész szám kell.",
    "settings.label_template": "Címke sablon",
    "settings.production_sheet_template": "Gyártmánylap sablon",
    "settings.template_reset_hint": (
        "Üresre törölve (vagy változatlanul) a beépített alapértelmezés marad érvényben."
    ),
    "settings.template_help": "Használható változók és jelölések",
    "settings.template_var.ingredient_list": (
        "Összetevők vesszővel, csökkenő sorrendben, allergének kiemelve, "
        "az összetett összetevők összetevői zárójelben"
    ),
    "settings.template_var.ingredient_table": (
        "Összetevők táblázatban, csoportonként egy oszlop (Piskóta | Töltelék …), "
        "mennyiséggel — külön bekezdésbe írd"
    ),
    "settings.template_var.allergens": "Az allergének listája (ismétlés nélkül)",
    "settings.template_var.portions": "Szelet szám (üres, ha nincs megadva)",
    "settings.template_var.fields": "Íz, téma, piskóta",
    "settings.template_var.customer": "Ügyfél neve",
    "settings.template_var.dates": "Határidő, mai nap",
    "settings.template_var.add_days": "Dátum + N nap (pl. fogyaszthatóság)",
    "settings.template_var.ucfirst": "Nagy kezdőbetű",
    "settings.template_var.condition": "Feltétel egy sorban",
    "settings.template_var.if_block": "Feltételes blokk",
    "settings.template_var.loops": "Ciklus a csoportokon / összetevőkön (i.name, i.line, i.text)",
    "settings.template_var.mark_allergen": "Félkövér + aláhúzott (allergén)",
    "settings.template_var.mark_bold": "Félkövér",
    "settings.template_var.mark_underline": "Aláhúzott",
    "settings.about": "Névjegy",
    "settings.version": "Verzió",
    # calendar
    "offers.generate_label": "Címke generálása",
    "offers.generate_production_sheet": "Gyártmánylap generálása",
    "documents.error_title": "Sablonhiba",
    "documents.error": "Sablonhiba{where}: {detail}",
    "documents.error_line": " ({line}. sor)",
    "documents.template_too_long": "A sablon túl hosszú (max. {n} karakter).",
    "documents.exponent_limit": "a kitevő legfeljebb {n} lehet",
    "documents.repeat_limit": "az ismétlés eredménye legfeljebb {n} hosszú lehet",
    "documents.error_hint": (
        "A dokumentum nem készült el. Javítsd a sablont a Beállítások oldalon."
    ),
    "calendar.title": "Naptár",
    "calendar.feed_name": "Anita Tortái — határidők",
    "calendar.prev_month": "Előző hónap",
    "calendar.next_month": "Következő hónap",
    "calendar.today": "Ma",
    "calendar.new_offer": "Új ajánlat erre a napra",
    "calendar.excluded_note": "Az elutasított ajánlatok nem jelennek meg a naptárban.",
    # calendar feed (subscription lives on the Beállítások page)
    "calendar.subscribe": "Naptár-feliratkozás",
    "calendar.subscribe_hint": (
        "Apple Naptár: Fájl → Új naptárelőfizetés… és illeszd be ezt a címet. "
        "A határidők ezután megjelennek a telefonodon és a gépeden is, és "
        "automatikusan frissülnek."
    ),
    "calendar.secret_warning": (
        "Ez a cím titkos: aki ismeri, látja az ügyfélneveket és az árakat. Ne oszd meg!"
    ),
    "calendar.disabled": ("A naptár-feliratkozás nincs beállítva (hiányzik a CALENDAR_TOKEN)."),
    # stats
    "stats.title": "Statisztika",
    "stats.all_years": "Összes év",
    "stats.scope.all": "Összesített adatok (minden év)",
    "stats.scope.year": "{year}. évi adatok (határidő szerint)",
    "stats.scope.month": "{year}. {month} adatai (határidő szerint)",
    "stats.all_months": "Összes hónap",
    "stats.month": "Hónap",
    "month.1": "január",
    "month.2": "február",
    "month.3": "március",
    "month.4": "április",
    "month.5": "május",
    "month.6": "június",
    "month.7": "július",
    "month.8": "augusztus",
    "month.9": "szeptember",
    "month.10": "október",
    "month.11": "november",
    "month.12": "december",
    "stats.kpi.offers": "Ajánlatok",
    "stats.kpi.won": "Elnyert (elfogadva + kész)",
    "stats.kpi.winrate": "Nyerési arány",
    "stats.kpi.winrate_hint": "elnyert / elküldött ajánlatok",
    "stats.kpi.revenue": "Bevétel",
    "stats.tip": "Borravaló",
    "stats.shortfall": "Hiány",
    "stats.cancellation": "Lemondási díj",
    "stats.materials": "Anyagköltség",
    "stats.base_split": "Kész munkák bontása",
    "stats.payment_methods": "Fizetési mód",
    "stats.open_deposits": "Előleg (folyamatban lévő rendelések)",
    "stats.planned_revenue": "Tervezett bevétel",
    "stats.planned_revenue_hint": "folyamatban lévő rendelések még ki nem fizetett része",
    "stats.shortfall_hint": "kész rendeléseken be nem folyt összeg",
    "stats.total": "Összesen",
    "stats.biz_profit": "Üzleti profit",
    "stats.biz_profit_hint": (
        "kész munkák · eladási ár − számított költség (a fizetett összegtől függetlenül)"
    ),
    "stats.biz_profit.avg_pct": "Átlagos profit %",
    "stats.biz_profit.avg": "Átlagos profit",
    "stats.biz_profit.total": "Összes profit",
    "stats.kpi.avg": "Átlagos ajánlatérték",
    "stats.kpi.drafts": "Vázlatok",
    "stats.kpi.new_customers": "Új ügyfelek",
    "stats.chart.revenue_year": "Éves bevétel",
    "stats.chart.revenue_month": "Havi bevétel",
    "stats.chart.offers_year": "Ajánlatok évente (elnyert kiemelve)",
    "stats.chart.offers_month": "Ajánlatok havonta (elnyert kiemelve)",
    "stats.status": "Ajánlatok státusz szerint",
    "stats.sponges": "Legnépszerűbb piskóták",
    "stats.flavors": "Legnépszerűbb ízek",
    "stats.themes": "Leggyakoribb témák",
    "stats.portions": "Ajánlatok szeletszám szerint",
    "stats.portions_hint": "csak az árazott, szeletszámmal megadott ajánlatok",
    "stats.kpi.per_portion": "Átlagos szeletár",
    "stats.kpi.per_portion_hint": "a végleges árak alapján",
    "stats.source": "Forrás",
    "stats.source.internal": "Belső",
    "stats.source.external": "Weboldal (külső)",
    "stats.count": "db",
    "stats.empty": "Még nincs adat.",
    # price-report e-mail
    "email.footer": "Anita Tortái — automatikus árfrissítés",
    "email.price_report.subject": "Árfrissítés: {changed} módosult, {missing} nem található",
    "email.price_report.heading": "Napi árfrissítés",
    "email.price_report.intro": "{checked} termékazonosítóval rendelkező összetevő ellenőrizve.",
    "email.price_report.changes_heading": "Módosult árak ({n})",
    "email.price_report.col_name": "Összetevő",
    "email.price_report.col_old": "Régi ár",
    "email.price_report.col_new": "Új ár",
    "email.price_report.missing_heading": "Nem található termékazonosítók ({n})",
    "email.price_report.unreliable_heading": (
        "{n} termék ára ellentmondásos a forrásban — ezeket NEM frissítettük:"
    ),
    "email.price_report.unreliable_note": (
        "A boltláncok egymásnak ellentmondó árat közöltek, ezért a korábbi ár "
        "maradt érvényben. Érdemes ellenőrizni és kézzel beállítani."
    ),
    "email.price_report.missing_note": (
        "Ezek az összetevők termékazonosítóval rendelkeznek, de a mai árfigyelő "
        "fájlban nem szerepeltek. Ellenőrizd a kódot az összetevőnél."
    ),
    "errors.cross_site": "Ez a kérés másik weboldalról érkezett, ezért nem hajtottuk végre.",
    # empty states
    "empty.no_results": "Nincs találat.",
}

CATALOGS: dict[str, dict[str, str]] = {"hu": HU}


def t(key: str, locale: str | None = None, **kwargs: object) -> str:
    """Translate a key. Falls back to the key itself if missing (visible in dev)."""
    cat = CATALOGS.get(locale or settings.default_locale, HU)
    text = cat.get(key, key)
    return text.format(**kwargs) if kwargs else text
