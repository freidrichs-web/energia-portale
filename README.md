# energia-portale

Offerte di luce e gas in Italia dagli open data del **Portale Offerte** di ARERA e Acquirente Unico: offerte PLACET (dal 2018), offerte del mercato libero (dal 2022), parametri regolati (oneri, trasporto, accise, IVA) e prezzi storici degli indici all'ingrosso (PUN e PSV).

Per chi compra o affitta: quanto costano oggi un kWh di luce e uno Smc di gas, da usare con i consumi stimati della casa per calcolare la bolletta annua.

## File

| File | Contenuto |
|---|---|
| `dati/prezzi_storici.csv` | Indici mensili dal 2020: `anno, mese, pun_eur_kwh, psv_eur_smc, pe_eur_kwh, cmem_eur_smc, pfor_eur_smc, psbil_eur_smc` |
| `dati/sintesi_mensile.csv` | Per mese, fornitura (energia elettrica, gas) e tipo di offerta (prezzo fisso, prezzo variabile), solo offerte PLACET per clienti domestici: numero di offerte e di venditori, quota fissa mediana (euro/anno), prezzo fisso mediano, spread mediano sull'indice, indice del mese e prezzo variabile stimato (indice + spread) |
| `dati/mensile/AAAA-MM/` | Una fotografia per mese (il primo giorno pubblicato del mese, indicato in `stato.json`) |
| `dati/ultimo/` | Stessi file per l'ultimo giorno pubblicato, sovrascritti a ogni aggiornamento |
| `dati/stato.json` | Giorno usato per ogni mese, file salvati, link dei prezzi storici |

File di ogni cartella:

| File | Contenuto |
|---|---|
| `placet_E.csv.gz`, `placet_G.csv.gz` | Offerte PLACET (condizioni standard ARERA) di luce e gas, una riga per offerta e area: venditore, tipo cliente, tipo offerta, quota fissa (`p_fix_f` per le fisse, `p_fix_v` per le variabili, euro/anno), prezzo dell'energia (`p_vol_mono` o per fasce `p_vol_f1..f3` per la luce in euro/kWh, `p_vol` per il gas in euro/Smc), `alpha` (spread sull'indice per le variabili), regione, provincia e comune quando l'offerta e' limitata a un'area |
| `mercato_libero_E.csv.gz`, `mercato_libero_G.csv.gz`, `mercato_libero_D.csv.gz` | Offerte del mercato libero (luce, gas, dual fuel), una riga per offerta. Le componenti di prezzo del venditore, il dispacciamento e gli sconti sono in colonne JSON (`componenti_impresa`, `dispacciamento`, `sconti`) con i codici del tracciato del Portale Offerte; le aree in `zone_regioni`, `zone_province`, `zone_comuni` (separate da `|`). Descrizioni e condizioni contrattuali non sono salvate |
| `parametri_placet_*.csv`, `parametri_mercato_libero_*.csv` | Parametri regolati usati dal Portale per calcolare la spesa: `nome_parametro, valore, descrizione` |

Note:
- Le offerte PLACET hanno condizioni uguali per tutti i venditori e sono la base piu' confrontabile: la sintesi usa solo queste. Per le variabili il prezzo dell'energia e' indice del mese (PUN per la luce, PSV per il gas) + `alpha`.
- I prezzi della sintesi sono solo la componente energia del venditore: per la bolletta completa vanno aggiunti trasporto, oneri di sistema, accise e IVA, che si trovano nei file dei parametri.
- Nel mercato libero i codici (`tipo_mercato`, `tipo_cliente`, `tipo_offerta`, `idx_prezzo_energia`, `macroarea`, `unita_misura`...) sono quelli del tracciato XML del Portale Offerte e non sono decodificati.

## Aggiornamento

Il workflow gira ogni lunedi' (o a mano da Actions). Aggiorna i prezzi storici e la cartella `ultimo`, salva la fotografia dei mesi che mancano e ricalcola la sintesi. Un mese gia' salvato non viene piu' riscaricato. Il primo recupero dello storico avviene a blocchi di 100 mesi per corsa.

Il portale rifiuta i collegamenti dai server di GitHub: lo script legge sempre tramite proxy pubblici italiani (elenchi di proxifly, proxyscrape, solproxy, ProxyGenerator e xyzs996, in `proxy_it.py`, come in notizie-portale), tiene il proxy che funziona e legge direttamente solo se nessun proxy risponde. Il traffico verso il portale resta HTTPS con verifica del certificato, quindi il proxy non puo' leggere ne' modificare i file. Se nessun proxy funziona, l'aggiornamento riprova alla corsa successiva.

Fonte: ARERA - Acquirente Unico, [Portale Offerte](https://www.ilportaleofferte.it/portaleOfferte/it/open-data.page), open data.
