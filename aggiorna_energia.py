"""Scarica gli open data del Portale Offerte luce e gas (ARERA - Acquirente Unico).

Uso:
  python aggiorna_energia.py                 aggiorna tutto (prezzi storici, ultimo giorno, mesi mancanti, sintesi)
  python aggiorna_energia.py --max-mesi 12   scarica al massimo 12 mesi storici per corsa (recupero graduale)
  python aggiorna_energia.py --solo-sintesi  ricalcola solo dati/sintesi_mensile.csv dai file gia' salvati

Per ogni mese passato si salva una sola fotografia (il primo giorno disponibile del mese):
un mese gia' salvato non viene piu' riscaricato. La cartella dati/ultimo/ contiene sempre
il giorno piu' recente e viene sovrascritta a ogni corsa.
"""
import argparse
import csv
import datetime
import gzip
import io
import json
import os
import re
import statistics
import sys
import time
import xml.etree.ElementTree as ET

import requests

import proxy_it

SITO = "https://www.ilportaleofferte.it"
PAGINA_OPEN_DATA = SITO + "/portaleOfferte/it/open-data.page"
BASE = SITO + "/portaleOfferte/resources/opendata/csv/"
DATI = "dati"
STATO_FILE = os.path.join(DATI, "stato.json")

PRIMO_MESE_PLACET = (2018, 7)
PRIMO_MESE_ML = (2022, 1)

HEADERS = {"User-Agent": "Mozilla/5.0 (open data energia)"}

# File di un giorno: chiave -> (cartella, nome file con {d} = AAAAMMGG)
FILE_PLACET = {
    "placet_E.csv": ("offerte", "PO_Offerte_E_PLACET_{d}.csv"),
    "placet_G.csv": ("offerte", "PO_Offerte_G_PLACET_{d}.csv"),
    "parametri_placet_E.csv": ("parametri", "PO_Parametri_E_{d}.csv"),
    "parametri_placet_G.csv": ("parametri", "PO_Parametri_G_{d}.csv"),
}
FILE_ML = {
    "mercato_libero_E.xml": ("offerteML", "PO_Offerte_E_MLIBERO_{d}.xml"),
    "mercato_libero_G.xml": ("offerteML", "PO_Offerte_G_MLIBERO_{d}.xml"),
    "mercato_libero_D.xml": ("offerteML", "PO_Offerte_D_MLIBERO_{d}.xml"),
    "parametri_mercato_libero_E.csv": ("parametriML", "PO_Parametri_Mercato_Libero_E_{d}.csv"),
    "parametri_mercato_libero_G.csv": ("parametriML", "PO_Parametri_Mercato_Libero_G_{d}.csv"),
}

# Proxy pubblici italiani (proxy_it.py, come in notizie-portale): il portale rifiuta i collegamenti dai server di
# GitHub (403), quindi si legge sempre tramite proxy e direttamente solo se nessun proxy risponde. Il traffico verso
# il portale e' HTTPS con verifica del certificato: il proxy fa solo da tunnel cifrato e non puo' leggere ne'
# alterare i file.
sessione = requests.Session()
sessione.headers.update(HEADERS)


def trova_proxy():
    """Sceglie il primo proxy italiano da cui il portale risponde (scartando quello in uso, se si e' interrotto);
    se nessun proxy arriva al portale prova la lettura diretta."""
    proxy_it.scarta(proxy_it.buono())
    return proxy_it.collega(sessione, PAGINA_OPEN_DATA, controllo=lambda r: "open data" in r.text.lower(),
                            max_proxy=80, timeout=(6, 20))


# ---------------------------------------------------------------- utilita'

def leggi_stato():
    if os.path.exists(STATO_FILE):
        with open(STATO_FILE, encoding="utf-8") as f:
            return json.load(f)
    return {"mesi": {}, "ultimo": None, "prezzi_storici": None}


def scrivi_stato(stato):
    os.makedirs(DATI, exist_ok=True)
    with open(STATO_FILE, "w", encoding="utf-8") as f:
        json.dump(stato, f, ensure_ascii=False, indent=2, sort_keys=True)


def scarica(url, tentativi=4, cambio_proxy=True):
    """Restituisce i byte del file, oppure None se non esiste (404)."""
    for t in range(1, tentativi + 1):
        try:
            r = sessione.get(url, timeout=(10, 300))
            if r.status_code == 404:
                return None
            r.raise_for_status()
            return r.content
        except requests.RequestException as e:
            if t == tentativi:
                # Un proxy gratuito puo' smettere di funzionare a meta' corsa: se ne cerca un altro una volta
                if cambio_proxy and sessione.proxies and trova_proxy():
                    return scarica(url, tentativi, cambio_proxy=False)
                raise
            print(f"  tentativo {t} fallito ({e}), riprovo", flush=True)
            time.sleep(5 * t)


def url_file(cartella, modello, giorno):
    # La cartella del mese NON ha lo zero davanti al mese: 2026_6, 2026_12
    return f"{BASE}{cartella}/{giorno.year}_{giorno.month}/" + modello.format(d=giorno.strftime("%Y%m%d"))


def testo(b):
    for codifica in ("utf-8-sig", "cp1252"):
        try:
            return b.decode(codifica)
        except UnicodeDecodeError:
            pass
    return b.decode("latin-1")


def scrivi_gz(percorso, righe, colonne):
    os.makedirs(os.path.dirname(percorso), exist_ok=True)
    buf = io.StringIO()
    w = csv.DictWriter(buf, fieldnames=colonne, extrasaction="ignore", lineterminator="\n")
    w.writeheader()
    for r in righe:
        w.writerow(r)
    nuovo = buf.getvalue().encode("utf-8")
    if os.path.exists(percorso):
        with gzip.open(percorso, "rb") as f:
            if f.read() == nuovo:
                return False
    with gzip.GzipFile(percorso, "wb", mtime=0) as f:
        f.write(nuovo)
    return True


def scrivi_testo(percorso, contenuto):
    os.makedirs(os.path.dirname(percorso), exist_ok=True)
    if os.path.exists(percorso):
        with open(percorso, encoding="utf-8") as f:
            if f.read() == contenuto:
                return False
    with open(percorso, "w", encoding="utf-8", newline="") as f:
        f.write(contenuto)
    return True


def num(v):
    if v is None:
        return None
    v = str(v).strip().replace(",", ".")
    if not v:
        return None
    try:
        return float(v)
    except ValueError:
        return None


# ------------------------------------------------------- prezzi storici

def aggiorna_prezzi_storici(stato):
    html = testo(scarica(PAGINA_OPEN_DATA))
    m = re.search(r'href="([^"]+\.csv)"[^>]*>\s*Prezzi storici', html, re.I) or \
        re.search(r'(/portaleOfferte/resources/cms/documents/[0-9a-f]+\.csv)', html)
    if not m:
        print("Link ai prezzi storici non trovato nella pagina open data", flush=True)
        return
    url = m.group(1)
    if url.startswith("/"):
        url = SITO + url
    righe = list(csv.reader(io.StringIO(testo(scarica(url))), delimiter=";"))
    colonne = ["anno_mese", "pun_eur_kwh", "psv_eur_smc", "pe_eur_kwh", "cmem_eur_smc", "pfor_eur_smc", "psbil_eur_smc"]
    out = io.StringIO()
    w = csv.writer(out, lineterminator="\n")
    w.writerow(["anno", "mese"] + colonne[1:])
    for r in righe[1:]:
        if not r or not r[0].strip().isdigit():
            continue
        am = r[0].strip()
        valori = [("" if num(x) is None else repr(num(x))) for x in r[1:len(colonne)]]
        w.writerow([am[:4], am[4:6]] + valori)
    if scrivi_testo(os.path.join(DATI, "prezzi_storici.csv"), out.getvalue()):
        print("Prezzi storici aggiornati", flush=True)
    stato["prezzi_storici"] = {"url": url, "scaricato": datetime.date.today().isoformat()}


# --------------------------------------------------------- offerte PLACET

COLONNE_PLACET = ["denominazione", "p_iva", "nome_offerta", "cod_offerta", "data_inizio", "data_fine",
                  "tipo_cliente", "tipo_offerta", "p_fix_f", "p_fix_v", "p_vol_f1", "p_vol_f2", "p_vol_f3",
                  "p_vol_bf1", "p_vol_bf23", "p_vol_mono", "p_vol", "alpha", "regione", "provincia", "comune",
                  "url_offerta"]


def leggi_placet(b):
    return list(csv.DictReader(io.StringIO(testo(b))))


# ---------------------------------------------------- mercato libero (XML)

COLONNE_ML = ["piva", "cod_offerta", "tipo_mercato", "tipo_cliente", "domestico_residente", "tipo_offerta",
              "offerta_singola", "nome_offerta", "durata", "garanzie", "idx_prezzo_energia", "coefficiente",
              "tipologia_fasce", "data_inizio", "data_fine", "consumo_min", "consumo_max", "potenza_min",
              "potenza_max", "componenti_regolate", "dispacciamento", "componenti_impresa", "sconti",
              "zone_regioni", "zone_province", "zone_comuni", "offerte_congiunte_ee", "offerte_congiunte_gas",
              "url_offerta", "url_sito_venditore"]


def _locale(tag):
    return tag.rsplit("}", 1)[-1]


def _figli(el, nome):
    return [c for c in el if _locale(c.tag) == nome]


def _val(el, *percorso):
    for nome in percorso:
        trovati = _figli(el, nome)
        if not trovati:
            return ""
        el = trovati[0]
    return (el.text or "").strip()


def _tutti(el, gruppo, campo):
    out = []
    for g in _figli(el, gruppo):
        for c in _figli(g, campo):
            if c.text and c.text.strip():
                out.append(c.text.strip())
    return out


def _foglie(el):
    d = {}
    for c in el:
        if len(c):
            d.setdefault(_locale(c.tag), []).append(_foglie(c))
        else:
            d[_locale(c.tag)] = (c.text or "").strip()
    return d


def leggi_mercato_libero(b):
    """Una riga per offerta. Testi lunghi (descrizioni, condizioni, servizi aggiuntivi) esclusi."""
    righe = []
    for _, el in ET.iterparse(io.BytesIO(b), events=("end",)):
        if _locale(el.tag) != "offerta":
            continue
        componenti = []
        for c in _figli(el, "ComponenteImpresa"):
            componenti.append({
                "nome": _val(c, "NOME"), "tipologia": _val(c, "TIPOLOGIA"), "macroarea": _val(c, "MACROAREA"),
                "prezzi": [_foglie(p) for p in _figli(c, "IntervalloPrezzi")],
            })
        sconti = []
        for s in _figli(el, "Sconto"):
            sconti.append({"nome": _val(s, "NOME"), "validita": _val(s, "VALIDITA"), "iva": _val(s, "IVA_SCONTO"),
                           "prezzi": [_foglie(p) for p in _figli(s, "PrezziSconto")]})
        dispacciamento = [_foglie(x) for x in _figli(el, "Dispacciamento")]
        righe.append({
            "piva": _val(el, "IdentificativiOfferta", "PIVA_UTENTE"),
            "cod_offerta": _val(el, "IdentificativiOfferta", "COD_OFFERTA"),
            "tipo_mercato": _val(el, "DettaglioOfferta", "TIPO_MERCATO"),
            "tipo_cliente": _val(el, "DettaglioOfferta", "TIPO_CLIENTE"),
            "domestico_residente": _val(el, "DettaglioOfferta", "DOMESTICO_RESIDENTE"),
            "tipo_offerta": _val(el, "DettaglioOfferta", "TIPO_OFFERTA"),
            "offerta_singola": _val(el, "DettaglioOfferta", "OFFERTA_SINGOLA"),
            "nome_offerta": _val(el, "DettaglioOfferta", "NOME_OFFERTA"),
            "durata": _val(el, "DettaglioOfferta", "DURATA"),
            "garanzie": _val(el, "DettaglioOfferta", "GARANZIE"),
            "idx_prezzo_energia": _val(el, "RiferimentiPrezzoEnergia", "IDX_PREZZO_ENERGIA"),
            "coefficiente": _val(el, "RiferimentiPrezzoEnergia", "COEFFICIENTE"),
            "tipologia_fasce": _val(el, "TipoPrezzo", "TIPOLOGIA_FASCE"),
            "data_inizio": _val(el, "ValiditaOfferta", "DATA_INIZIO"),
            "data_fine": _val(el, "ValiditaOfferta", "DATA_FINE"),
            "consumo_min": _val(el, "CaratteristicheOfferta", "CONSUMO_MIN"),
            "consumo_max": _val(el, "CaratteristicheOfferta", "CONSUMO_MAX"),
            "potenza_min": _val(el, "CaratteristicheOfferta", "POTENZA_MIN"),
            "potenza_max": _val(el, "CaratteristicheOfferta", "POTENZA_MAX"),
            "componenti_regolate": "|".join(_tutti(el, "ComponentiRegolate", "CODICE")),
            "dispacciamento": json.dumps(dispacciamento, ensure_ascii=False) if dispacciamento else "",
            "componenti_impresa": json.dumps(componenti, ensure_ascii=False) if componenti else "",
            "sconti": json.dumps(sconti, ensure_ascii=False) if sconti else "",
            "zone_regioni": "|".join(_tutti(el, "ZoneOfferta", "REGIONE")),
            "zone_province": "|".join(_tutti(el, "ZoneOfferta", "PROVINCIA")),
            "zone_comuni": "|".join(_tutti(el, "ZoneOfferta", "COMUNE")),
            "offerte_congiunte_ee": "|".join(_tutti(el, "OffertaDual", "OFFERTE_CONGIUNTE_EE")),
            "offerte_congiunte_gas": "|".join(_tutti(el, "OffertaDual", "OFFERTE_CONGIUNTE_GAS")),
            "url_offerta": _val(el, "DettaglioOfferta", "Contatti", "URL_OFFERTA"),
            "url_sito_venditore": _val(el, "DettaglioOfferta", "Contatti", "URL_SITO_VENDITORE"),
        })
        el.clear()
    return righe


# ------------------------------------------------------ salvataggio giorno

def salva_giorno(giorno, cartella_dest, con_ml):
    """Scarica tutti i file di un giorno in cartella_dest. Restituisce l'elenco dei file salvati."""
    salvati = []
    for nome, (cart, modello) in FILE_PLACET.items():
        b = scarica(url_file(cart, modello, giorno))
        if b is None:
            continue
        if nome.startswith("placet_"):
            scrivi_gz(os.path.join(cartella_dest, nome + ".gz"), leggi_placet(b), COLONNE_PLACET)
            salvati.append(nome + ".gz")
        else:
            scrivi_testo(os.path.join(cartella_dest, nome), testo(b).replace("\r\n", "\n"))
            salvati.append(nome)
    if con_ml:
        for nome, (cart, modello) in FILE_ML.items():
            b = scarica(url_file(cart, modello, giorno))
            if b is None:
                continue
            if nome.endswith(".xml"):
                csv_nome = nome.replace(".xml", ".csv.gz")
                scrivi_gz(os.path.join(cartella_dest, csv_nome), leggi_mercato_libero(b), COLONNE_ML)
                salvati.append(csv_nome)
                del b
            else:
                scrivi_testo(os.path.join(cartella_dest, nome), testo(b).replace("\r\n", "\n"))
                salvati.append(nome)
    return salvati


def _prova(url):
    """Chiede solo i primi byte del file (per sapere se esiste)."""
    for t in range(3):
        try:
            return sessione.get(url, headers={"Range": "bytes=0-10"}, timeout=(10, 60))
        except requests.RequestException:
            if t == 2:
                if sessione.proxies and trova_proxy():
                    return sessione.get(url, headers={"Range": "bytes=0-10"}, timeout=(10, 60))
                raise
            time.sleep(5)


def primo_giorno_disponibile(anno, mese, ultimo_giorno=31):
    for g in range(1, ultimo_giorno + 1):
        try:
            giorno = datetime.date(anno, mese, g)
        except ValueError:
            break
        cart, modello = FILE_PLACET["placet_E.csv"]
        r = _prova(url_file(cart, modello, giorno))
        if r.status_code in (200, 206):
            return giorno
    return None


def ultimo_giorno_disponibile(oggi):
    for i in range(0, 15):
        giorno = oggi - datetime.timedelta(days=i)
        cart, modello = FILE_PLACET["placet_E.csv"]
        r = _prova(url_file(cart, modello, giorno))
        if r.status_code in (200, 206):
            return giorno
    return None


def mesi_da(primo, fino):
    a, m = primo
    while (a, m) <= fino:
        yield a, m
        m += 1
        if m == 13:
            a, m = a + 1, 1


# ------------------------------------------------------------- sintesi

def _mediana(valori):
    valori = [v for v in valori if v is not None]
    return round(statistics.median(valori), 6) if valori else ""


def calcola_sintesi():
    """Una riga per mese, fornitura e tipo di offerta, sulle offerte PLACET per clienti domestici."""
    indici = {}
    ps = os.path.join(DATI, "prezzi_storici.csv")
    if os.path.exists(ps):
        with open(ps, encoding="utf-8") as f:
            for r in csv.DictReader(f):
                indici[f"{r['anno']}-{r['mese']}"] = (num(r["pun_eur_kwh"]), num(r["psv_eur_smc"]))
    righe_out = []
    cartella_mesi = os.path.join(DATI, "mensile")
    if not os.path.isdir(cartella_mesi):
        return
    for mese in sorted(os.listdir(cartella_mesi)):
        for forn in ("E", "G"):
            p = os.path.join(cartella_mesi, mese, f"placet_{forn}.csv.gz")
            if not os.path.exists(p):
                continue
            with gzip.open(p, "rt", encoding="utf-8") as f:
                righe = [r for r in csv.DictReader(f) if (r.get("tipo_cliente") or "").strip().lower() == "domestico"]
            # Una stessa offerta puo' comparire su piu' righe (una per area): si conta una volta
            viste, uniche = set(), []
            for r in righe:
                chiave = r.get("cod_offerta") or "|".join(r.get(k, "") for k in ("p_iva", "tipo_offerta", "p_fix_f",
                                                                                    "p_fix_v", "p_vol_mono", "p_vol", "alpha"))
                if chiave in viste:
                    continue
                viste.add(chiave)
                uniche.append(r)
            indice = indici.get(mese, (None, None))[0 if forn == "E" else 1]
            for tipo in ("prezzo fisso", "prezzo variabile"):
                gruppo = [r for r in uniche if (r.get("tipo_offerta") or "").strip().lower() == tipo]
                if not gruppo:
                    continue
                if tipo == "prezzo fisso":
                    if forn == "E":
                        prezzi = []
                        for r in gruppo:
                            v = num(r.get("p_vol_mono"))
                            if v is None:
                                fasce = [num(r.get(k)) for k in ("p_vol_f1", "p_vol_f2", "p_vol_f3")]
                                fasce = [x for x in fasce if x is not None]
                                v = sum(fasce) / len(fasce) if fasce else None
                            prezzi.append(v)
                    else:
                        prezzi = [num(r.get("p_vol")) for r in gruppo]
                    quota = [num(r.get("p_fix_f")) for r in gruppo]
                    alpha = []
                else:
                    prezzi = []
                    alpha = [num(r.get("alpha")) for r in gruppo]
                    quota = [num(r.get("p_fix_v")) for r in gruppo]
                med_alpha = _mediana(alpha)
                stimato = ""
                if tipo == "prezzo variabile" and indice is not None and med_alpha != "":
                    stimato = round(indice + med_alpha, 6)
                righe_out.append({
                    "mese": mese, "fornitura": "energia elettrica" if forn == "E" else "gas",
                    "unita": "euro/kWh" if forn == "E" else "euro/Smc", "tipo_offerta": tipo,
                    "offerte": len(gruppo), "venditori": len({r.get("p_iva") for r in gruppo}),
                    "quota_fissa_mediana_euro_anno": _mediana(quota),
                    "prezzo_fisso_mediano": _mediana(prezzi) if prezzi else "",
                    "spread_mediano": med_alpha,
                    "indice_del_mese": "" if indice is None else indice,
                    "prezzo_variabile_stimato": stimato,
                })
    colonne = ["mese", "fornitura", "unita", "tipo_offerta", "offerte", "venditori", "quota_fissa_mediana_euro_anno",
               "prezzo_fisso_mediano", "spread_mediano", "indice_del_mese", "prezzo_variabile_stimato"]
    out = io.StringIO()
    w = csv.DictWriter(out, fieldnames=colonne, lineterminator="\n")
    w.writeheader()
    w.writerows(righe_out)
    if scrivi_testo(os.path.join(DATI, "sintesi_mensile.csv"), out.getvalue()):
        print("Sintesi mensile aggiornata", flush=True)


# ----------------------------------------------------------------- main

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--max-mesi", type=int, default=24)
    ap.add_argument("--solo-sintesi", action="store_true")
    args = ap.parse_args()

    if args.solo_sintesi:
        calcola_sintesi()
        return

    stato = leggi_stato()
    oggi = datetime.date.today()

    if not trova_proxy():
        print("Portale Offerte non raggiungibile, riprovo alla prossima corsa", file=sys.stderr)
        sys.exit(1)

    aggiorna_prezzi_storici(stato)
    scrivi_stato(stato)

    # Ultimo giorno pubblicato: sovrascrive dati/ultimo/
    giorno = ultimo_giorno_disponibile(oggi)
    if giorno and stato.get("ultimo", {}) and stato["ultimo"].get("giorno") == giorno.isoformat():
        print(f"Ultimo giorno {giorno} gia' salvato", flush=True)
    elif giorno:
        print(f"Ultimo giorno disponibile: {giorno}", flush=True)
        salvati = salva_giorno(giorno, os.path.join(DATI, "ultimo"), con_ml=True)
        stato["ultimo"] = {"giorno": giorno.isoformat(), "file": salvati}
        scrivi_stato(stato)
    else:
        print("Nessun file pubblicato negli ultimi 15 giorni", flush=True)

    # Mesi storici: una fotografia per mese, mai riscaricata
    fatti = 0
    for anno, mese in mesi_da(PRIMO_MESE_PLACET, (oggi.year, oggi.month)):
        chiave = f"{anno}-{mese:02d}"
        if chiave in stato["mesi"]:
            continue
        if fatti >= args.max_mesi:
            print(f"Raggiunto il limite di {args.max_mesi} mesi per corsa: il resto alla prossima", flush=True)
            break
        g = primo_giorno_disponibile(anno, mese)
        if g is None:
            if (anno, mese) < (oggi.year, oggi.month):
                stato["mesi"][chiave] = {"giorno": None, "file": [], "nota": "nessun file pubblicato"}
                scrivi_stato(stato)
            continue
        print(f"Mese {chiave}: giorno {g}", flush=True)
        salvati = salva_giorno(g, os.path.join(DATI, "mensile", chiave), con_ml=(anno, mese) >= PRIMO_MESE_ML)
        stato["mesi"][chiave] = {"giorno": g.isoformat(), "file": salvati}
        scrivi_stato(stato)
        fatti += 1

    calcola_sintesi()


if __name__ == "__main__":
    try:
        main()
    except requests.RequestException as e:
        print(f"Errore di rete verso il Portale Offerte: {e}", file=sys.stderr)
        sys.exit(1)
