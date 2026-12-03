# scada-lite

Framework SCADA leggero e modulare in Python: **daemon OPC UA** verso PLC Siemens S7-1500,
**logger storico su MariaDB** e **HMI configurabile** PySide6. I tre sottosistemi sono
indipendenti e comunicano solo attraverso l'interfaccia `TagSource`.

```
            tags.csv / tags.xlsx          plant.yaml               hmi_project.json
                    │                         │                          │
                    ▼                         ▼                          ▼
             ┌─────────────┐   TagSource   ┌──────────────┐        ┌───────────┐
  PLC ◄─OPC UA─►│ plc_daemon │◄────────────►│  tag_logger  │──────► │  MariaDB  │
             │ OpcUaTagSource│  (ABC)       └──────────────┘        └───────────┘
             └─────────────┘      ▲
             MockTagSource ───────┤         ┌──────────────────────────────┐
             (sviluppo/demo)      └─────────│ hmi: SourceBridge → TagBus → │
                                            │      widget (Qt signals)      │
                                            └──────────────────────────────┘
```

## Struttura

```
config/
  plant.yaml           configurazione impianto (una sezione per sottosistema)
  tags.csv             tabella tag: name, node_id, data_type, writable, description (+ colonne libere)
  hmi_project.json     pagine e widget dell'HMI
sql/bootstrap.sql      creazione database/utente/tabella per il DBA
src/
  scada_core/          core condiviso, nessuna dipendenza da Qt né da OPC UA
    models.py          DataType, TagDefinition, TagValue (timestamp UTC), Quality, coerce_value
    interfaces.py      TagSource (ABC) + BaseTagSource (subscriber, cache, validazione scritture)
    registry.py        TagRegistry da CSV/XLSX
    config.py          YAML/JSON con ${VAR:-default} e percorsi relativi
    sources.py         factory/plugin delle sorgenti ("opcua", "mock", ...)
    simulation.py      generatori simulati condivisi (mock e PLC simulato)
    mock_source.py     MockTagSource
    logging_setup.py   loguru (+ intercettazione del logging di asyncua/aiomysql)
  plc_daemon/          OpcUaTagSource, backoff, PLC simulato, CLI
  tag_logger/          politiche periodic/on_change, coda a lotti, MariaDBStore, migrazioni
  hmi/                 TagBus, SourceBridge, finestra, widget
    widgets/           button, led, numeric_display, numeric_input, bar_gauge
tests/                 pytest (core, OPC UA end-to-end, logger, HMI offscreen)
```

## Installazione

Python 3.11+.

```bash
python -m venv .venv
# Windows:  .venv\Scripts\activate      Linux:  source .venv/bin/activate
pip install -e ".[dev]"        # sviluppo (include PySide6 e pytest)
# pip install -e ".[hmi]"      # postazione operatore
# pip install -e .             # solo daemon/logger su server headless
```

## Avvio rapido senza PLC

```bash
# HMI con dati simulati
python -m hmi -c config/plant.yaml --source mock

# Logger con dati simulati, record stampati a console invece che su MariaDB
python -m tag_logger -c config/plant.yaml --source mock --dry-run
```

Prova end-to-end via OPC UA reale, con un PLC simulato che espone gli stessi node_id
dell'S7-1500 (`ns=3;s="DB_HMI"."..."`):

```bash
python -m plc_daemon.simulator -c config/plant.yaml          # terminale 1
python -m plc_daemon run -c config/plant.yaml --dry-run      # terminale 2: daemon + logger
python -m hmi -c config/plant.yaml                           # terminale 3: HMI via OPC UA
```

## Comandi

| Comando | Scopo |
|---|---|
| `python -m plc_daemon run [--no-logger] [--dry-run] [--watch]` | connessione al PLC e, se `logger.enabled`, registrazione su DB nello stesso processo |
| `python -m plc_daemon read Tank_Level Motor_Running` | lettura puntuale (messa in servizio) |
| `python -m plc_daemon write Speed_Setpoint 1200` | scrittura (solo tag `writable`) |
| `python -m plc_daemon list` | elenco dei tag configurati |
| `python -m plc_daemon.simulator` | PLC simulato OPC UA |
| `python -m tag_logger [--dry-run]` | logger standalone |
| `python -m hmi [--project file] [--edit]` | HMI |

Tutti accettano `-c <config>` e `--source opcua|mock`. Dopo `pip install` esistono anche
gli eseguibili `scada-daemon`, `scada-logger`, `scada-hmi`, `scada-opcua-sim`.

## Configurazione

Tutto in `config/plant.yaml` (commentato). Le credenziali si passano con variabili
d'ambiente: `PLC_ENDPOINT`, `PLC_USER`, `PLC_PASSWORD`, `DB_HOST`, `DB_USER`, `DB_PASSWORD`.

### Tabella tag (`tags.csv` / `tags.xlsx`)

| colonna | obbl. | note |
|---|---|---|
| `name` | sì | univoco, usato da logger e HMI |
| `node_id` | sì | es. `ns=3;s="DB_HMI"."Motor_Start"` (in CSV le virgolette si raddoppiano) |
| `data_type` | sì | nomi Siemens (`Bool`, `Int`, `DInt`, `Real`, `LReal`, `Word`...) o OPC UA (`Int16`, `Float`...) |
| `writable` | no | `true/false/sì/no/1/0/x`; default false |
| `description` | no | |
| altre | no | conservate in `TagDefinition.extra` (es. `unit`, mostrata dai widget numerici) |

Il separatore `,` o `;` (Excel in italiano) viene riconosciuto in automatico. Gli errori
vengono riportati tutti insieme, con il numero di riga.

### Logger

Per ogni tag: `mode: periodic` + `interval_s`, oppure `mode: on_change` + `deadband` facoltativa;
`enabled: false` lo disattiva. `include_all: true` registra anche i tag non elencati con i `defaults`.

Tabella `tag_log`: `tag_name, value (DOUBLE: numeri e bool 0/1), value_text (stringhe), quality,
timestamp_utc DATETIME(6)`. Il timestamp è sempre UTC (sessione DB forzata a `+00:00`); la
conversione all'ora locale si fa solo in visualizzazione (esempio con `CONVERT_TZ` in `sql/bootstrap.sql`).

Lo schema viene creato/migrato all'avvio (`tag_logger/schema.py`: migrazioni versionate,
`IF NOT EXISTS`, lock `GET_LOCK`). Se MariaDB non è raggiungibile, i record restano in coda
(fino a `max_queue_size`; oltre si scartano i più vecchi) e il flush riprova.

### HMI

Il progetto descrive canvas, pagine e widget (`id, type, tag, x, y, width, height, label, props`).
Le proprietà di ogni tipo sono documentate in testa al relativo modulo in `src/hmi/widgets/`.
**Modalità modifica** (Ctrl+E): si trascinano i widget, si ridimensionano dall'angolo in
basso a destra con aggancio alla griglia, e con Ctrl+S si salva il progetto. In modalità
modifica le scritture sono bloccate.

- **Palette "Oggetti"** (a sinistra, visibile solo in modifica): si trascina un tipo di widget
  sulla pagina, oppure doppio click per aggiungerlo alla pagina corrente. Tasto destro su
  un punto vuoto della pagina → *Aggiungi qui*. L'id viene generato in automatico (`led_1`, ...).
- **Proprietà** (doppio click sull'oggetto, tasto destro → *Proprietà…*, oppure Alt+Invio):
  id, **tag di riferimento** (elenco con ricerca, tipo/scrivibilità/descrizione e avviso se il
  tag non è adatto al widget), etichetta, posizione/dimensioni e le `props` del tipo.
  Un campo vuoto significa "valore predefinito". I tag nuovi vengono sottoscritti subito.
- Oggetto selezionato: frecce per spostarlo di un passo di griglia (Shift = 1 px),
  Ctrl+D duplica, Canc elimina, Esc deseleziona; dal tasto destro anche primo piano/sfondo.

Un widget con tag in qualità non GOOD (PLC scollegato, nodo inesistente) è mostrato in grigio
con un badge `!`; il tooltip ne spiega il motivo.

## Estendere

- **Nuovo driver** (Modbus, S7 nativo, altro server): sottoclasse di `BaseTagSource` che
  implementa `start/stop/read_tag/write_tag` e chiama `self._dispatch(TagValue)`; poi
  `register_source("modbus", "pacchetto.modulo:Classe.from_config")`.
- **Nuovo widget**: sottoclasse di `HmiWidget` con `type_name`, decorata con `@register_widget`,
  che implementa `build()` e `on_value()`; poi importarla in `hmi/widgets/__init__.py`.
  Per palette e dialogo proprietà dichiarare `display_name`, `default_size`, `tag_kind`
  (`any`/`bool`/`numeric`), `needs_writable` e `props_schema` (tuple di `PropDef`).
- **Nuova politica di logging**: sottoclasse di `LogPolicy` più una voce in `POLICY_TYPES`.
- **Nuova colonna nella tabella tag**: nessuna modifica al codice, si legge da `tag.extra`.
- **Schema DB**: aggiungere una `Migration` in coda a `MIGRATIONS` e aggiornare `sql/bootstrap.sql`
  (un test verifica che restino allineati).

## Note per l'S7-1500

- In TIA Portal: attivare il server OPC UA della CPU, e sulle variabili del DB spuntare
  *Accessibile da HMI/OPC UA* e, per i tag `writable`, *Scrivibile da HMI/OPC UA*.
  Il controllo `writable` di scada-lite è un ulteriore livello di sicurezza, non sostituisce
  quello del PLC.
- I node_id simbolici hanno la forma `ns=3;s="NomeDB"."Variabile"` (il namespace va verificato
  con un client OPC UA, ad esempio UaExpert).
- Le scritture inviano il VariantType esatto (`Int` → Int16, `Real` → Float) e **nessun
  timestamp**: l'S7-1500 rifiuta le scritture che ne contengono.
- Sicurezza: con `policy: Basic256Sha256` (o le Aes*) servono un certificato client e la sua chiave
  (`opcua.security`). Il certificato va reso attendibile sulla CPU, e `application_uri` deve
  coincidere con l'URI SAN del certificato.

## Test

```bash
pytest                    # 96 test; l'HMI gira offscreen (QT_QPA_PLATFORM=offscreen)
SCADA_TEST_MARIADB=mysql://user:pwd@127.0.0.1:3306/scada_test pytest -m mariadb   # integrazione DB reale
```

I test OPC UA avviano un server asyncua in-process e verificano lettura, scrittura, protezione
dei tag non scrivibili, subscription, tag inesistenti e riconnessione dopo il riavvio del server.

## Limiti dell'MVP

- HMI, daemon e logger condividono i dati *in-process*: l'HMI apre una propria connessione OPC UA
  al PLC (l'S7-1500 regge più sessioni). Un'IPC tra processi (es. un daemon che ridistribuisce
  i valori) si può aggiungere come nuova `TagSource` senza toccare HMI e logger.
- L'editor non ha annulla/ripristina né selezione multipla; pagine e canvas si modificano ancora nel JSON.
- La scrittura da HMI non ha autenticazione operatore né audit su DB (le scritture vanno nel log applicativo).
