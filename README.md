# scada-lite

Framework SCADA leggero e modulare in Python: **daemon** verso PLC Siemens S7-1500 (OPC UA),
Rockwell/Allen-Bradley (EtherNet/IP), Omron (FINS), Modbus TCP/RTU, CAN bus e CANopen,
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
  connections.yaml     connessioni ai PLC (una per PLC/driver)
  cameras.yaml         telecamere dell'oggetto «Telecamera» (istantanee JPEG / MJPEG)
  tags.csv             tabella tag: indirizzo, tipo, connessione, polling, registrazione, allarmi
  hmi_project.json     pagine e widget dell'HMI
  images/              immagini/SVG usate dal progetto HMI (percorsi relativi)
sql/bootstrap.sql      creazione database/utente/tabella per il DBA
windows/               installazione su Windows: build.sh prepara la cartella, script .bat/.ps1
src/
  scada_core/          core condiviso, nessuna dipendenza da Qt né da OPC UA
    models.py          DataType, TagDefinition, TagValue (timestamp UTC), Quality, coerce_value
    interfaces.py      TagSource (ABC) + BaseTagSource (subscriber, cache, validazione scritture)
    registry.py        TagRegistry: lettura/scrittura CSV/XLSX, validazione delle righe
    connections.py     connessioni e driver (campi, validazione indirizzi, prova di connessione)
    multi_source.py    MultiTagSource: una sorgente per connessione, instradamento dei tag
    tag_config.py      tabella tag + connessioni come configurazione modificabile
    alarms.py          AlarmEngine: allarmi Bool e soglie con isteresi, riconoscimento
    config.py          YAML/JSON con ${VAR:-default} e percorsi relativi
    sources.py         factory/plugin delle sorgenti ("opcua", "mock", ...)
    simulation.py      generatori simulati condivisi (mock e PLC simulato)
    mock_source.py     MockTagSource
    formulas.py        formule dei tag calcolati: valutatore sicuro (ast), formula di scrittura, controlli
    derived.py         DerivedTagSource: tag calcolati (driver "derived") sugli altri tag
    logging_setup.py   loguru (+ intercettazione del logging di asyncua/aiomysql)
  plc_daemon/          OpcUaTagSource, backoff, PLC simulato, CLI
  tag_logger/          politiche periodic/on_change, coda a lotti, MariaDBStore, migrazioni
  web_remote/          accesso remoto: servizio HTTPS (aiohttp), utenti/TOTP/sessioni, client web (PWA)
  hmi/                 TagBus, SourceBridge, finestra, editor, editor dei tag, allarmi, trend, immagini, macro (modello, motore, editor)
    widgets/           button, led, numeric_display, numeric_input, text_input, slider (slider, knob), ais_targets, bar_gauge, gauge, text, image, multistate, shapes (rect, ellipse, polygon, line), trend, page_button, macro_button, recipe_button, viewer_button
tests/                 pytest (core, OPC UA end-to-end, logger, HMI offscreen)
  fixtures/            copia fissa della configurazione d'esempio usata dai test
```

## Manuale utente

`docs/manuale/` contiene il manuale utente in PDF: installazione, configurazione, oggetti HMI con
illustrazioni, driver e collegamenti hardware.

```bash
python docs/manuale/genera_manuale.py      # dist/Manuale_utente_scada-lite.pdf
```

- **Sorgenti**: i capitoli sono in `capitoli/*.md`, gli schemi dei collegamenti in `img/*.svg`.
- **Illustrazioni**: le immagini degli oggetti sono disegnate dalle classi vere, sul progetto di
  `tests/fixtures`.
- **Tabelle**: quelle delle proprietà degli oggetti (`{{proprieta:tipo}}`) e delle impostazioni dei
  driver (`{{impostazioni:driver}}`) sono generate dal codice, così restano allineate al programma.
- **Strumenti**: servono il pacchetto `markdown` (dipendenze `dev`) e Chrome o Chromium per la
  stampa in PDF.
- **Pacchetto Windows**: `windows/build.sh` lo genera e lo include come `MANUALE_UTENTE.pdf`.
- **Guida per l'operatore dell'accesso remoto**: `python docs/guida_operatore/genera_guida.py`
  crea `dist/Guida_operatore_accesso_remoto.pdf`, 4 pagine da stampare e consegnare con le
  credenziali (spazio per indirizzo e utente, app di autenticazione, accesso passo per passo,
  problemi frequenti). La schermata di accesso è fotografata dalla vera pagina del servizio; nel
  pacchetto Windows è `GUIDA_OPERATORE_ACCESSO_REMOTO.pdf`.
- **Test**: un test controlla che ogni oggetto e ogni driver sia documentato.

## Installazione su Linux

```bash
./installa.sh               # postazione: librerie di sistema, Python, .venv con tutte le dipendenze
./installa.sh --dev         # sviluppo: in più pytest
./installa.sh --verifica    # controlla soltanto cosa manca
```

Lo script (rilanciabile, aggiorna solo ciò che serve):
- mostra l'EULA e chiede di accettarlo (si scrive «si»); l'accettazione è registrata in
  `eula-accettata.txt` (utente, PC, data, impronta SHA-256 del testo) e richiesta di nuovo solo se il
  testo cambia. Per le installazioni automatiche: `--accetta-eula`;
- installa con `apt`, `dnf`, `zypper` o `pacman` (chiede la password di sudo) le librerie xcb/OpenGL
  di Qt per l'HMI e `can-utils`; se manca un Python 3.11+ con `venv`, installa anche quello;
- crea `.venv` e installa scada-lite in modalità modificabile con tutte le dipendenze: OPC UA,
  pycomm3 (Rockwell), pyserial (Modbus RTU), python-can (CAN/CANopen), MariaDB, PySide6;
- verifica che ogni libreria si importi (`python -m scada_core.verifica_installazione`, utile
  anche dopo) e che l'HMI riesca ad aprire la sessione grafica;
- aggiunge l'utente al gruppo `dialout` (porte seriali: vale dal prossimo accesso);
- crea le voci nel menu delle applicazioni (SCADA - Avvia, Modifica pagine, Demo, Arresta, Log).

Altre opzioni:

| Opzione | Effetto |
|---|---|
| `--can can0:250000` | servizio systemd che attiva l'interfaccia SocketCAN all'avvio e quando si collega l'adattatore (ripetibile) |
| `--avvio-automatico` | avvia SCADA all'accesso dell'utente |
| `--scarica DIR` / `--pacchetti DIR` | prepara i pacchetti su un PC con Internet, poi installa senza Internet (stessa architettura e versione di Python) |
| `--senza-sistema` | niente sudo: solo l'ambiente Python |
| `--accetta-eula` | accetta l'EULA senza chiedere (installazioni automatiche) |
| `--senza-menu`, `--rimuovi` | senza voci di menu / toglie menu, avvio automatico e servizi CAN |

`scada.sh` legge, se esiste, `config/ambiente.env` (`NOME=valore`, una per riga: indirizzi dei PLC,
credenziali del DB); le variabili già definite nell'ambiente hanno la precedenza.

A mano, senza lo script: `python3 -m venv .venv && .venv/bin/pip install -e ".[dev]"`
(oppure `.[hmi]` per una postazione operatore, `.` per un server headless).

## Avvio con lo script

```bash
./scada.sh start --demo     # PLC simulati (uno per connessione locale) + daemon/logger in dry-run + HMI
./scada.sh start            # impianto reale: daemon + logger su MariaDB + HMI
./scada.sh status           # processi, raggiungibilità di ogni connessione OPC UA e di MariaDB
./scada.sh logs [daemon|hmi|sim]
./scada.sh stop             # oppure restart [opzioni]
```

Altre opzioni: `--sim`, `--dry-run`, `--no-logger`, `--no-hmi`, `--edit`, `-c FILE` (`./scada.sh` senza argomenti
mostra l'aiuto). I componenti già attivi, anche se avviati a mano, non vengono duplicati; l'output
di ciascuno è in `<cartella dei log>/<componente>.console.log`.

**Log e storico.** La cartella dei log è quella di `logging.file` in `plant.yaml` (default `logs/`);
si cambia dall'HMI in modalità modifica, menu *Impostazioni › Cartella e opzioni dei log*, con il
controllo del disco (meglio uno diverso da quello di sistema). La seguono anche `scada.sh`/`scada.bat`
(log della console), il registro e il log del servizio di accesso remoto. *Visualizza › Log e storico*
(F9), o un *Pulsante log / storico* su una pagina, apre la consultazione dei file di log (filtro per
livello e testo, aggiornamento automatico) e dei record di `tag_log` su MariaDB (per tag e periodo,
esportazione CSV). `python -m scada_core.log_paths -c config/plant.yaml` stampa la cartella in uso.

## Installazione su Windows

```bash
windows/build.sh            # crea dist/scada-lite-windows/ e dist/scada-lite-windows.zip
                            # e il pacchetto di solo aggiornamento dist/scada-lite-windows-aggiornamento(.zip)
```

**Aggiornare un impianto già installato**: si usa `scada-lite-windows-aggiornamento.zip`, uguale al
pacchetto completo ma senza `config\` (progetto, tag, connessioni, impostazioni, utenti remoti,
ricette) e senza l'installer di Python. Si ferma SCADA, si salva una copia di `config\`, si copia
il contenuto sopra la cartella dell'installazione ("Sostituisci i file") e si rilancia
`installa.bat`; istruzioni in `AGGIORNAMENTO.txt` dentro il pacchetto. Lanciato da solo, fuori da
un'installazione, `installa.bat` lo riconosce e lo dice. `--no-update` salta questo pacchetto.

La cartella contiene l'installer di Python 3.12, scada-lite e tutte le dipendenze per Windows
64 bit, comprese quelle dei driver (pycomm3, pyserial, python-can): l'installazione funziona senza
Internet. Contiene anche la configurazione attuale di `config/` e gli script:

- `installa.bat` mostra l'EULA nel Blocco note e chiede di accettarlo (`-AccettaEula` per le
  installazioni automatiche; registrato in `eula-accettata.txt`), poi installa Python se manca, crea `.venv` con tutte le librerie, ne verifica
  l'importazione e crea i collegamenti (desktop e menu Start > SCADA), senza diritti di
  amministratore. Con `-AvvioAutomatico` avvia SCADA all'accesso dell'utente.
- `scada.bat start|stop|status|logs` fa lo stesso lavoro di `scada.sh`. Le variabili d'ambiente
  (endpoint dei PLC, credenziali del DB) vanno in `config\ambiente.env`.
- `disinstalla.bat` toglie i collegamenti e l'avvio automatico.

Su Windows i processi in background non ricevono segnali: `scada stop` crea `run\<componente>.stop`
(variabile `SCADA_STOP_FILE`), così daemon e logger si fermano in modo ordinato e svuotano la coda.
Opzioni del build: `--online` (pacchetti scaricati da Internet durante l'installazione),
`--no-python`, `--no-zip`, `--config CARTELLA`. Istruzioni per l'utente: `windows/LEGGIMI.txt`.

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
| `python -m plc_daemon list` | elenco dei tag configurati (con connessione e allarmi) |
| `python -m plc_daemon.simulator` | PLC simulati OPC UA: uno per ogni connessione con endpoint locale |
| `python -m tag_logger [--dry-run]` | logger standalone |
| `python -m hmi [--project file] [--edit]` | HMI |
| `python -m web_remote` | accesso remoto alla visualizzazione (HTTPS) |
| `python -m web_remote gestione` (o `./scada.sh remoto`) | finestra «Gestione remota»: utenti, avvio/arresto del servizio, registro (anche dall'HMI: Modifica → Gestione remota…) |
| `python -m scada_core.licensing [codice \| stato \| attiva file.lic]` (o `./scada.sh licenza`) | codice richiesta di questo PC, licenza in uso, attivazione |
| `python -m web_remote utenti aggiungi mario --ruolo operatore` | utenti remoti (anche `elenco`, `password`, `totp`, `ruolo`, `disattiva`, `attiva`, `rimuovi`) |

Tutti accettano `-c <config>`; `--source opcua|mock` usa un unico driver per tutti i tag
invece delle connessioni di `connections.yaml`. Dopo `pip install` esistono anche
gli eseguibili `scada-daemon`, `scada-logger`, `scada-hmi`, `scada-opcua-sim`, `scada-remote`, `scada-remote-gui`, `scada-licenza`.

## Configurazione

Tre file in `config/`: `plant.yaml` (commentato: logger, DB, impostazioni comuni dei driver,
HMI, simulazione), `connections.yaml` (i PLC) e la tabella tag. Le ultime due si gestiscono anche
dall'HMI (**Modifica → Tag e connessioni…**). Le credenziali si passano con variabili
d'ambiente: `PLC_ENDPOINT`, `PLC2_ENDPOINT`, `PLC_USER`, `PLC_PASSWORD`, `DB_HOST`, `DB_USER`, `DB_PASSWORD`.

### Connessioni (`connections.yaml`)

Una voce per PLC (o driver), con `name`, `driver` (`opcua`, `rockwell`, `omron`, `modbus_tcp`, `modbus_rtu`, `can`, `canopen`, `nmea0183`, `nmea2000`, `mock`), `description` e le
impostazioni del driver: per OPC UA `endpoint`, `poll_ms` (intervallo di aggiornamento della
connessione), `username`, `password`, `timeout_s`, `security_policy`, `timestamps` (`pc`,
predefinito: i campioni portano l'ora di ricezione sul PC; `plc`: l'ora del PLC, solo con orologio
sincronizzato via NTP, altrimenti trend e storico risultano spostati; lo sfasamento dell'orologio
del PLC oltre un minuto è segnalato nel log del daemon). Ciò che non è indicato
viene dalla sezione `opcua` di `plant.yaml` (certificati, riconnessione...). Ogni connessione ha
la propria sessione e riconnessione: un PLC spento non ferma gli altri. Se il file non esiste vale
la configurazione storica (una connessione `plc` con la sezione `opcua`).

```yaml
connections:
- name: linea1            # CompactLogix
  driver: rockwell
  host: 192.168.1.10
  family: logix           # logix | micro800 | slc
  poll_ms: 250
- name: pressa            # Omron CJ2M
  driver: omron
  host: 192.168.250.1
  protocol: udp           # udp | tcp
```

#### Rockwell / Allen-Bradley (EtherNet/IP)

Basato sulla libreria [pycomm3](https://github.com/ottowayi/pycomm3) (`pip install pycomm3`, già
tra le dipendenze). Impostazioni: `host`, `family`, `slot` (ControlLogix: slot della CPU, default 0),
`path` (percorso CIP completo per il routing tra moduli, es. `10.0.0.5/bp/2/enet/192.168.1.20/bp/0`),
`poll_ms`, `timeout_s`.

| Famiglia | PLC | Indirizzo (`node_id`) |
|---|---|---|
| `logix` | ControlLogix, CompactLogix, GuardLogix | nome del tag: `Motor_Start`, `Program:MainProgram.Speed`, `Recipe.Temp`, `Values[3]`, `Status.5` (bit di un DINT) |
| `micro800` | Micro820/850/870 | nome del tag globale |
| `slc` | SLC 500, MicroLogix 1100/1400, PLC-5 | file dati: `N7:0`, `F8:2`, `B3:0/5`, `T4:0.ACC`, `ST9:0` |

All'apertura il driver scarica dal PLC le definizioni dei tag (i tag di programma solo se la
tabella ne usa); le letture di molti tag vanno in un'unica richiesta multipla.

#### Omron (FINS)

Protocollo FINS su UDP (porta 9600, il più comune) o TCP, implementato senza librerie esterne.
Vale per CJ, CS, CP e NJ/NX (su NJ/NX le variabili vanno mappate su aree di memoria, es. `D`).
Impostazioni: `host`, `protocol`, `port`, `dest_node`/`source_node` (vuoti = ultimo numero degli
IP), `dest_net`, `word_order`, `poll_ms`, `timeout_s`.

| Indirizzo | Significato |
|---|---|
| `D100`, `D100.05` | parola / bit dell'area DM |
| `CIO10`, `10.01` | parola / bit CIO |
| `W20`, `H5`, `A200` | aree Work, Holding, Auxiliary (anche `.bit`) |
| `E0_100` | parola 100 del banco EM 0 (banchi 0–C) |
| `T5`, `C5` | valore attuale di timer e contatori |
| `D200[20]` | stringa di 20 caratteri da D200 |

Il numero di parole segue il tipo del tag (`Int`/`Word` 1, `DInt`/`Real` 2, `LReal` 4); nei valori
su più parole la parola bassa è al primo indirizzo (`word_order: high_first` per l'ordine opposto).
Le letture di tag vicini della stessa area sono unite in un solo blocco.

#### Modbus TCP e Modbus RTU

Protocollo implementato senza librerie esterne (per la porta seriale serve `pyserial`, già tra le
dipendenze). `modbus_tcp`: `host`, `port` (502), `unit_id`. `modbus_rtu`: `port` = porta seriale
(`/dev/ttyUSB0`, `COM3`) oppure un gateway seriale/Ethernet in modalità RTU su TCP
(`tcp://192.168.1.60:4001`), `baudrate`, `parity` (N/E/O), `stopbits`, `unit_id`, `delay_ms`
(pausa tra le richieste, predefinita 3,5 caratteri). Comuni: `byte_order`, `max_gap`,
`write_function`, `poll_ms`, `timeout_s`.

| Indirizzo | Significato |
|---|---|
| `HR100` / `40101` | holding register (FC3; scrittura FC6, o FC16 su più registri) |
| `IR5` / `30006` | input register (FC4, sola lettura) |
| `CO10` / `00011` | coil (FC1, scrittura FC5) |
| `DI3` / `10004` | discrete input (FC2, sola lettura) |
| `HR10.3` | bit di un registro (scrittura con lettura-modifica-scrittura) |
| `HR200[20]` | stringa di 20 caratteri |
| `2:HR10` | dispositivo (unit id) 2 invece di quello della connessione |

`HR100` è l'indirizzo di protocollo (da 0); la notazione Modicon a 5 o 6 cifre parte da 1
(`40001` = `HR0`). I valori a 32/64 bit seguono `byte_order`: `ABCD` standard, `CDAB` parole
scambiate (molto diffuso), `BADC`, `DCBA`. Le letture di registri vicini sono unite (al più 125
registri, buchi fino a `max_gap`); se un blocco unito copre indirizzi che il dispositivo rifiuta
(eccezione 02) i suoi tag vengono letti uno per uno. Su seriale un dispositivo muto rende BAD solo
i suoi tag; su TCP l'assenza totale di risposte riapre la connessione.

#### CAN bus e CANopen

L'accesso al bus usa [python-can](https://python-can.readthedocs.io) (già tra le dipendenze):
`interface` (`socketcan`, `pcan`, `kvaser`, `ixxat`, `vector`, `slcan`, …), `channel`
(`can0`, `PCAN_USBBUS1`, …), `bitrate`. Su Windows serve il driver dell'adattatore (es. PEAK).

Driver `can` (frame grezzi, J1939 e protocolli proprietari): `0x181:0` = byte 0 del frame 0x181,
`0x181:2.3` = bit 3 del byte 2, `0x18FF50E5:0` = ID esteso (automatico sopra 0x7FF), `0x300:0[8]`
= stringa. I byte usati seguono il tipo del tag; `byte_order` little (Intel) o big (Motorola).
I tag si aggiornano appena arriva il frame; con `rx_timeout_ms` diventano BAD se il frame smette
di arrivare. Scrivere un tag invia il frame con quell'ID (lungo fino all'ultimo byte usato dai tag,
gli altri byte restano quelli già scritti); con `tx_cycle_ms` i frame scritti sono rinviati
periodicamente.

Driver `canopen` (SDO, PDO, NMT e heartbeat implementati qui):

| Indirizzo | Significato |
|---|---|
| `6041:00` | oggetto 0x6041 sotto-indice 0 del nodo della connessione (SDO, letto a polling) |
| `5/6064:00` | stesso, sul nodo 5 |
| `6041:00.3` | bit 3 dell'oggetto (scrittura con lettura-modifica-scrittura) |
| `1008:00[16]` | stringa (SDO segmentato) |
| `0x185:0`, `PDO:0x185:2.3` | dati di un PDO / frame (sempre con `0x` o `PDO:`) |
| `HB`, `5/HB` | stato NMT dall'heartbeat (numero, o testo con un tag String); BAD dopo 3 s senza heartbeat |

Impostazioni: `node_id` (nodo predefinito degli SDO), `nmt_start` (`no`/`nodo`/`tutti`: porta
in operational alla connessione), `sync_ms` (produce il SYNC se non c'è già un master),
`rx_timeout_ms`, `tx_cycle_ms`. Il tipo del tag deve corrispondere a quello dell'oggetto
(es. `UInt` per un UNSIGNED16): le scritture SDO inviano esattamente quei byte.

#### NMEA 0183 e NMEA 2000 (strumentazione nautica)

Due driver **in sola lettura e solo ascolto**: gli strumenti trasmettono da soli, i tag si
aggiornano a ogni messaggio e diventano BAD se il dato non arriva da più di `rx_timeout_ms`
(default 5000; 0 = nessun controllo). Scrivere un tag di queste connessioni dà errore.

Driver `nmea0183` (GPS, bussole, ecoscandagli, anemometri, multiplexer). `port`: seriale
(`/dev/ttyUSB0`, `COM3`, con `baudrate` 4800 standard o 38400), `tcp://host:porta` (multiplexer e
gateway Wi-Fi/Ethernet, es. `tcp://192.168.1.20:10110`) oppure `udp://:10110` (ascolto UDP). Il
checksum è verificato (`checksum: required` scarta anche le frasi senza checksum).

| Indirizzo | Significato |
|---|---|
| `RMC.lat`, `RMC.lon`, `RMC.sog`, `RMC.cog`, `RMC.valid` | campi con nome, da qualunque talker (GP, GN, II…) |
| `GPRMC.lat` | solo dal talker GP (con due GPS) |
| `GGA.altitude`, `HDT.heading`, `DPT.depth`, `MTW.temperature`, `VHW.stw`, `ROT.rate`, `RSA.rudder` | altri campi |
| `MWV/R.speed`, `MWV/R.angle`, `MWV/T.speed` | vento apparente (R) o vero (T): il qualificatore è obbligatorio |
| `RPM/E1.rpm` | giri del motore 1 (E) o dell'asse (S) |
| `XDR/Barometer`, `XDR/Barometer.unit` | trasduttore XDR con quel nome (pressione, temperatura, tensione…) |
| `RMC:7`, `PGRME:1` | campo grezzo n. 7 (dopo l'identificativo), anche di frasi proprietarie |

Frasi con campi con nome: RMC, GGA, GLL, VTG, HDG, HDT, HDM, THS, ROT, RSA, DPT, DBT, DBS, DBK,
MTW, MWV, MWD, VWR, VHW, VLW, XTE, RPM, XDR, MDA, ZDA; l'elenco dei campi compare nell'errore
se se ne scrive uno sbagliato. Latitudine e longitudine sono in gradi decimali (S e W negativi);
le altre grandezze nelle unità della frase (nodi, metri, °C). Se la frase dichiara dati non
validi (RMC/GLL con stato V, GGA con qualità 0, MWV/ROT/RPM/XTE con stato V) i suoi campi sono BAD;
restano leggibili `valid`, `quality`, `time` e `date`.

Driver `nmea2000` (bus CAN nautico a 250 kbit/s: motori, serbatoi, batterie, strumenti). Il driver
non trasmette nulla e non prende un indirizzo sul bus, quindi non può disturbare la rete. Accesso:
adattatore CAN con python-can (`interface` `socketcan`, `pcan`, `kvaser`, `slcan`…, come per CAN)
oppure `interface: ydraw` per i gateway in formato RAW (Yacht Devices YDWG-02/YDEN-02 con
`channel: tcp://192.168.4.1:1457` o `udp://:1456`, YDNU-02 con la porta seriale). I messaggi
fast-packet (oltre 8 byte) sono ricomposti; PGN proprietari fast-packet non noti si aggiungono in
`fast_packet` (es. `130820, 65280`).

| Indirizzo | Significato |
|---|---|
| `127488.rpm` | giri del motore, istanza 0 (senza `[n]` l'istanza è 0) |
| `127488[1].rpm`, `127489[1].oil_pressure` | motore 1 |
| `130306[2].speed`, `130306[2].angle` | vento apparente (`[3]` vero rispetto alla barca, `[0]` rispetto al nord): obbligatorio |
| `130312[instance=0,source=2].temperature` | filtro su più campi |
| `127488@23.rpm` | solo dal dispositivo con indirizzo sorgente 23 |
| `127501[0].s3` | stato del 3° interruttore del banco 0 (tag Bool) |
| `65280:2`, `65280:2.3` | byte 2 (o bit 3 del byte 2) del messaggio, lunghezza secondo il tipo del tag |

PGN con campi con nome:

| PGN | Contenuto | Campi |
|---|---|---|
| 127245 | timone | `position`, `angle_order` |
| 127250 | prua | `heading`, `deviation`, `variation` |
| 127251 / 127257 | accostata, assetto | `rate` [°/min] / `yaw`, `pitch`, `roll` |
| 127488 | motore, rapido | `rpm`, `boost` [bar], `tilt` |
| 127489 | motore, parametri | `oil_pressure` [bar], `oil_temp`, `temperature` [°C], `alternator` [V], `fuel_rate` [L/h], `hours`, `coolant_pressure`, `fuel_pressure`, `load`, `torque` [%], `status1`, `status2` |
| 127493 | trasmissione | `gear` (0 avanti, 1 folle, 2 indietro), `oil_pressure`, `oil_temp` |
| 127501 | banco interruttori | `s1` … `s28` |
| 127505 | serbatoio | `level` [%], `capacity` [L], `type` |
| 127506 / 127508 | batteria | `soc`, `soh` [%], `time_remaining` [min] / `voltage`, `current`, `temperature` |
| 128259 / 128267 / 128275 | velocità, profondità, log | `stw`, `sog` / `depth`, `offset` [m] / `total`, `trip` [nm] |
| 129025 / 129026 / 129029 | posizione, COG/SOG, GNSS | `lat`, `lon` / `cog`, `sog` / `lat`, `lon`, `altitude`, `satellites`, `hdop`, `date`, `time` |
| 129283 / 129539 | fuori rotta, DOP | `xte` [m] / `hdop`, `vdop` |
| 130306 | vento | `speed`, `angle` |
| 130310 / 130311 | ambiente | `water_temp`, `air_temp`, `pressure` [hPa] / `temperature`, `humidity`, `pressure` |
| 130312 / 130313 / 130314 / 130316 | temperatura, umidità, pressione | `temperature` (°C), `humidity` (%), `pressure` (hPa) |
| 126992 | ora | `date`, `time` |

Unità: angoli in gradi, velocità in nodi (con il suffisso `_ms` in m/s, es. `128259.sog_ms`),
temperature in °C. I valori «non disponibile» trasmessi dallo strumento rendono il tag BAD.
Per entrambi i driver «Prova connessione» ascolta 2 secondi ed elenca frasi o PGN e dispositivi
ricevuti: il modo più rapido per sapere che cosa trasmette la rete di bordo.

**AIS** (con entrambi i driver): i bersagli arrivano dalle frasi `!AIVDM` (`!AIVDO` = nave propria)
di un ricevitore o transponder AIS su NMEA 0183, oppure dai PGN 129038, 129039, 129041, 129794,
129809 e 129810 su NMEA 2000. Messaggi decodificati: tipi 1-3, 4, 5, 18, 19, 21, 24, 27, anche in
più parti. Un bersaglio non ricevuto da più di `ais_timeout_min` (10) minuti viene rimosso.

| Indirizzo | Significato |
|---|---|
| `AIS/247123456.sog` | campo del bersaglio con quell'MMSI |
| `AIS/NEAREST.name`, `AIS/NEAREST2.distance` | bersaglio più vicino, secondo più vicino… (fino a 50) |
| `AIS/CPA.cpa`, `AIS/CPA.tcpa`, `AIS/CPA.name` | bersaglio con il CPA minore tra quelli in avvicinamento entro `cpa_horizon_min` (60) minuti; `CPA2`… i successivi |
| `AIS/OWN.lat`, `AIS/OWN.sog`, `AIS/OWN.mmsi` | nave propria |
| `AIS.count` | numero di bersagli presenti |
| `AIS.targets` | elenco in JSON (tag String) dei 100 bersagli più vicini, per l'oggetto «Bersagli AIS» |

Campi: `mmsi`, `name`, `callsign`, `imo`, `class` (A, B, AtoN, base), `ship_type`, `ship_type_text`,
`nav_status`, `nav_status_text` (es. «all'ancora»), `lat`, `lon`, `sog` [kn], `cog`, `heading`,
`rot` [°/min], `length`, `beam`, `draught` [m], `destination`, `age` [s], e calcolati rispetto alla
nave propria `distance` [nm], `bearing` [°], `cpa` [nm], `tcpa` [min] (negativo = già passato).
La nave propria si ricava dal GPS della stessa connessione (RMC, GGA, GLL, VTG, HDT, `!AIVDO`;
su NMEA 2000 i PGN 129025, 129029, 129026, 127250): senza posizione distanza e CPA sono BAD.
Un allarme anticollisione si ottiene con le soglie della tabella tag, ad esempio `alarm_low` = 0,5
su un tag `AIS/CPA.cpa`. Un tag di un bersaglio che manca o di un dato non ancora ricevuto (il nome
arriva ogni 6 minuti) è BAD con il motivo.

**Oggetto «Bersagli AIS»** (HMI e accesso remoto): si collega a un tag String con indirizzo
`AIS.targets` (da non registrare nello storico) e mostra un radar centrato sulla nave propria e/o
l'elenco dei bersagli (*Vista*: `radar+elenco`, `radar`, `elenco`). Sul radar: cerchi di distanza,
nord in alto o prua in alto (*Orientamento*), vettore di rotta lungo lo spazio percorso in
*Vettore di rotta* minuti; navi di classe A in verde, classe B in azzurro, boe e stazioni a terra in
giallo, ferme come cerchi. In rosso i bersagli pericolosi: CPA sotto *CPA di allarme* (0,5 nm)
entro *TCPA di allarme* (15 min); nell'elenco sono i primi, poi gli altri per distanza. Toccando un
bersaglio (sul radar o nell'elenco) compaiono i dettagli: nome, MMSI, nominativo, tipo, stato,
posizione, velocità, rotta, distanza, rilevamento, CPA, TCPA, dimensioni e destinazione.
+ e − cambiano la portata (da 0,25 a 48 nm; quella iniziale è *Portata radar*).

**Simulazione di bordo**: con `port: sim` (NMEA 0183) o `interface: sim` (NMEA 2000), e sempre con
la licenza DEMO al posto della porta o del bus configurati, i driver ricevono frasi e frame veri
generati da una scena simulata, quindi funzionano tutti gli indirizzi. La nave propria naviga a
6,5 nodi su un cerchio di 1,5 nm al largo di Genova. Ci sono GPS, bussola, vento apparente e vero,
profondità, log, temperature, pressione, due motori, serbatoi, batteria e banco interruttori.
Il traffico AIS comprende navi in transito, una all'ancora, un peschereccio, due imbarcazioni di
classe B, una boa e una stazione costiera. Ogni 25 minuti una nave da carico (GRANDE NAVIGATORE)
arriva in rotta di collisione con CPA 0,2 nm, per provare gli allarmi su CPA e TCPA. La scena dipende
solo dall'ora, quindi HMI, accesso remoto e daemon mostrano gli stessi bersagli.

Tutti questi driver leggono a polling solo i tag in uso (per gruppi di `poll_ms`), notificano solo le
variazioni, rileggono subito un tag appena scritto e si riconnettono con backoff esponenziale; un
indirizzo errato rende BAD solo quel tag. L'editor delle connessioni ha la «Prova connessione»
(modello e firmware del PLC).

Un nuovo driver (es. Modbus TCP) si aggiunge con `register_connection_driver()` (sorgente) e
`register_driver()` (campi e validazione degli indirizzi per l'editor).

**Tag calcolati** (driver `derived`, nessuna impostazione): ogni tag della connessione ha una
formula al posto dell'indirizzo, calcolata a ogni variazione dei tag che usa. Servono a
correggere o convertire il valore letto prima di mostrarlo, registrarlo o usarlo per gli allarmi.

```yaml
- name: calcolati
  driver: derived
```

| `node_id` (formula) | `data_type` | note |
|---|---|---|
| `Tank_Raw * 0.1 + 2` | Real | guadagno e offset |
| `scale(Level_Raw, 0, 27648, 0, 100)` | Real | scala lineare grezzo → ingegneristico |
| `(T1 + T2) / 2` | Real | calcolo su più tag |
| `Motor_Running and not Alarm_Active` | Bool | condizione |
| `"Blocco" if Fault else "Pronta"` | String | testo di stato |

Operatori aritmetici, confronti, `and/or/not`, `a if c else b`, operatori sui bit; funzioni
`abs min max round floor ceil trunc sqrt exp log log10 sin cos tan asin acos atan atan2 degrees
radians hypot int float bool str scale clamp bit if_`; `tag("Nome.con.punti")` per i nomi non
semplici. La formula è analizzata con `ast` e valutata senza `eval`: niente attributi, import o
funzioni non elencate. Il risultato è convertito nel tipo del tag (interi arrotondati). Un tag
usato BAD, o un errore di calcolo, rende BAD il tag calcolato con il motivo. Sono ammesse catene di
tag calcolati, non i riferimenti circolari (segnalati dall'editor e all'avvio). Con
`write_formula`, es. `Boiler_Setpoint = (value - 32) / 1.8`, il tag diventa scrivibile: il valore
impostato è convertito e scritto nel tag destinazione. In DEMO e con `--source` i tag calcolati
restano calcolati.

### Tabella tag (`tags.csv` / `tags.xlsx`)

| colonna | obbl. | note |
|---|---|---|
| `name` | sì | univoco, senza spazi, usato da logger e HMI |
| `connection` | no | connessione del tag; vuota = la prima di `connections.yaml` |
| `node_id` (o `address`) | sì | indirizzo nel PLC, es. `ns=3;s="DB_HMI"."Motor_Start"` (in CSV le virgolette si raddoppiano) |
| `data_type` | sì | nomi Siemens (`Bool`, `Int`, `DInt`, `Real`, `LReal`, `Word`...) o OPC UA (`Int16`, `Float`...) |
| `writable` | no | `true/false/sì/no/1/0/x`; default false |
| `write_formula` | no | tag calcolati scrivibili: `Destinazione = espressione con value` |
| `description`, `unit` | no | |
| `poll_ms` | no | aggiornamento del singolo tag (una subscription OPC UA per intervallo); vuoto = quello della connessione |
| `log` | no | registrazione: `off`, `on_change`, `periodic`; vuoto = regole del logger in `plant.yaml` |
| `log_interval_s` / `log_deadband` | no | intervallo per `periodic` / variazione minima per `on_change` |
| `alarm_on` | no | tag Bool: allarme quando vale `true` (o `false`) |
| `alarm_low` / `alarm_high` | no | tag numerici: soglie di allarme di minimo / massimo |
| `alarm_deadband` | no | isteresi di rientro delle soglie |
| `alarm_text` | no | testo dell'allarme (vuoto = descrizione) |
| altre | no | conservate (e riscritte al salvataggio) in `TagDefinition.extra` |

Il separatore `,` o `;` (Excel in italiano) viene riconosciuto in automatico. Gli errori
vengono riportati tutti insieme, con il numero di riga. Al salvataggio dall'HMI la versione
precedente resta in `tags.csv.bak`.

Il daemon controlla ogni 2 s tabella tag e `connections.yaml`: se cambiano li ricarica da solo
(connessioni e logger compresi). Una configurazione non valida viene segnalata nel log e resta
in uso la precedente.

### Logger

Le regole per tag vengono dalle colonne `log*` della tabella. In `plant.yaml`, `logger.tags`
le può ancora sovrascrivere (`mode: periodic` + `interval_s`, oppure `mode: on_change` +
`deadband`; `enabled: false` disattiva) e l'editor lo segnala. `include_all: true` registra anche
i tag senza regola, con i `defaults`.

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
  Ctrl+D duplica, Canc elimina, Esc deseleziona.
- **Livelli**: *Porta in primo piano* (Alt+Home), *Porta avanti* (Alt+PagSu), *Porta indietro*
  (Alt+PagGiù), *Porta sullo sfondo* (Alt+Fine) dal tasto destro, dal menu *Modifica* o dalla
  barra. L'ordine è quello della lista nel progetto (l'ultimo sta sopra); avanti/indietro
  scavalcano il primo oggetto sovrapposto. Un oggetto coperto si seleziona col tasto destro su
  quello che lo copre › *Seleziona oggetto qui sotto*.
- **Barra strumenti** (visibile solo in modifica): nuova/proprietà/elimina pagina, proprietà,
  duplica, elimina e livelli dell'oggetto selezionato, salva. Gli stessi comandi sono nei menu.
- **Pagine** (menu *Pagina*): *Nuova pagina…* (Ctrl+T) la inserisce dopo quella corrente con
  le stesse dimensioni; *Sposta a sinistra/destra* (o trascinando la scheda); *Elimina pagina…*
  avvisa se dei pulsanti pagina la usano. L'id della pagina è ricavato dal titolo alla
  creazione e non cambia rinominandola, così i pulsanti che la richiamano restano validi.
- **Tag e connessioni** (Ctrl+Maiusc+T, menu Modifica o barra strumenti): elenco dei tag con
  ricerca e filtro per connessione; per ogni tag nome, connessione, indirizzo (con composizione
  guidata `S7…` da DB e variabile), tipo, scrivibilità, polling, registrazione e allarme. Nuovo,
  duplica, elimina (con avviso se il tag è usato nelle pagine), **importa** da CSV/Excel (unisci o
  sostituisci) ed **esporta**. Nella scheda Connessioni si aggiungono PLC e si prova la connessione.
- **Navigazione OPC UA** (nell'editor dei tag): `Sfoglia…` accanto all'indirizzo, oppure
  *Sfoglia OPC UA…* nella barra dei tag. Mostra lo spazio degli indirizzi del server come un
  albero che si carica a mano a mano che si aprono le cartelle; su un S7-1500 il percorso è PLC ›
  DataBlocksGlobal › blocco dati. Per ogni variabile si vedono tipo, accesso (R o R/W), valore
  attuale e l'eventuale tag che la usa già, ed è possibile filtrare l'albero.
  - Con `Sfoglia…` la variabile scelta diventa l'indirizzo del tag selezionato, insieme a tipo e
    scrivibilità.
  - Con *Sfoglia OPC UA…* le variabili selezionate (Ctrl o Maiusc) diventano nuovi tag. Il nome
    del tag è quello della variabile; se esiste già, gli si antepone quello del blocco. Le
    variabili già presenti fra i tag vengono saltate.
  - Strutture e array non sono utilizzabili direttamente: si aprono e si scelgono i singoli
    elementi.
  - La navigazione usa una propria connessione, con le impostazioni della connessione scelta
    (anche se non ancora salvate).
  - Il PLC simulato (`python -m plc_daemon.simulator`) espone la stessa struttura a cartelle.
  "Salva e applica" valida tutto (nomi, indirizzi secondo il driver, soglie), salva, ricarica
  l'HMI senza riavvio e aggiorna nelle pagine i tag rinominati.
- **Proprietà pagina** (Ctrl+P, menu Pagina o tasto destro su un punto vuoto): titolo,
  **dimensioni in pixel** (con formati comuni 800×480 … 1920×1080; avviso se degli oggetti
  escono dai bordi), colore e immagine di sfondo con adattamento (`cover`, `contain`,
  `stretch`, `center`, `tile`). Una pagina senza `width`/`height` usa quelle di `canvas`.
  **Adatta allo schermo**: in esercizio la pagina si scala alla finestra, *Adatta* mantenendo le
  proporzioni (bande ai lati) o *Estendi* riempiendola; *Nessuno* la lascia a dimensione reale con
  le barre di scorrimento. Il predefinito del progetto è `canvas.scale` (`fit` se assente); ogni
  pagina può averne uno proprio (`scale`). In modifica la pagina è sempre a dimensione reale.
  Visualizza → *Schermo intero* (F11) per i pannelli operatore.
- **Visibilità in esercizio** (nelle proprietà di ogni oggetto): *Nascondi se* e *Disattiva se*
  con un tag Bool facoltativo e il valore che attiva la condizione (TRUE o FALSE). Nascosto:
  l'oggetto sparisce. Disattivato: resta visibile, velato e non accetta click. Se il tag non ha
  un valore valido l'oggetto nascondibile resta visibile e quello disattivabile resta disattivato
  (nessun comando senza sapere se è permesso). In modifica gli oggetti sono sempre visibili e
  riportano la condizione in basso. Nel JSON: `hide_tag`, `hide_when`, `disable_tag`, `disable_when`.

**Inserimento numerico.** Con *Tastierino a schermo* (attivo di default, pensato per i pannelli
touch) toccando il valore si apre un tastierino con tasti grandi: cifre, virgola, ±, ⌫, C, OK e
Annulla; mostra il range ammesso e non chiude finché il valore non è valido (funziona anche con la
tastiera fisica). Disattivandolo si scrive direttamente nel campo e si conferma con Invio o ✓.
Con *Pulsanti ▲▼* ai bordi del campo compaiono ▼ e ▲: ogni tocco scrive subito il valore attuale
± *Passo ▲▼*, entro minimo e massimo; tenendoli premuti si ripetono. I ▲▼ ci sono anche
nell'accesso remoto (lì per scrivere si usa la tastiera del telefono o del PC).

**Inserimento testo.** Mostra e modifica un tag String scrivibile (codici lotto, nomi, note).
Con *Tastiera a schermo* (attiva di default) toccando il campo si apre una tastiera alfanumerica
con tasti grandi: lettere con le accentate italiane, cifre, ⇧ (maiuscole), *?123* (simboli),
spazio, ⌫, C, OK e Annulla; si scrive in fondo al testo e funziona anche con la tastiera fisica.
Disattivandola si scrive nel campo e si conferma con Invio o ✓. *Lunghezza massima* (0 = nessun
limite) e il divieto di a capo e tabulazioni valgono anche nell'accesso remoto, dove sono
controllati dal server; *Nascondi testo* mostra • al posto dei caratteri.

**Slider e manopola (potenziometri).** *Slider* è un potenziometro lineare, orizzontale o
verticale; *Manopola* è un potenziometro rotativo (angolo di rotazione regolabile, default 270°).
Si collegano a un tag numerico scrivibile; proprietà: minimo, massimo (default 0–100), passo
(0 = nessun arrotondamento), decimali, unità, colore, divisioni della scala, dimensione del valore.
Il trascinamento è **relativo**: il cursore si sposta di quanto si muove il dito e non salta dove
si tocca, così un tocco involontario non cambia il valore. La manopola si gira attorno al centro
(vicino al centro conta lo spostamento verticale). Durante il trascinamento il valore in
anteprima è arancione; si scrive **al rilascio** oppure, con *Scrittura* = `continuous`, anche
mentre si trascina (al massimo ogni 250 ms). *Chiedi conferma* chiede conferma prima di scrivere.
Da tastiera: frecce ± passo, PagSu/PagGiù ± 10 passi, Home/Fine minimo/massimo. Funzionano
anche nell'accesso remoto, dove il server ricontrolla range e passo.

Oggetti disponibili oltre a pulsante, LED, visualizzatore, inserimento numerico, slider, manopola e barra:

| Oggetto | Uso |
|---|---|
| **Testo** | testo su più righe con carattere, dimensione, grassetto/corsivo/sottolineato, colori, sfondo, bordo, allineamento. Se collegato a un tag, `{value}` e `{unit}` mostrano il valore (es. `Livello {value} {unit}`). |
| **Data e ora** | data e ora del PC dell'impianto, aggiornate ogni secondo, con lo stile del Testo. Formato a segnaposto: `{date}` `{time}` `{hm}` `{weekday}` `{day}` `{month}` `{month_name}` `{year}` `{hour}` `{minute}` `{second}` `{week}` (es. `{weekday} {date} {time}`). Nell'accesso remoto mostra l'ora del server, non quella del dispositivo. |
| **Immagine** | SVG, PNG, JPG… con adattamento e opacità. Portata sullo sfondo fa da sinottico; sopra un'immagine si possono mettere testi e comandi. Tasto destro › *Usa come sfondo della pagina* la trasforma nello sfondo della pagina. |
| **Pulsante pagina** | apre la pagina scelta (elenco delle pagine del progetto). Testo vuoto = titolo della pagina; sulla sua stessa pagina di destinazione prende il "colore pagina attiva", così una barra di navigazione copiata su ogni pagina indica dove ci si trova. |
| **Gauge** | strumento analogico a lancetta, ad arco di riempimento o entrambi. Si impostano minimo e massimo, intervallo delle tacche di misura (numerate) e di divisione, decimali della scala, ampiezza dell'arco (270° classico, 240° tachimetro, 180° semicerchio, 90° quadrante) e rotazione, fasce colorate (`2400-2700 #f1c40f; 2700-3000 #e74c3c`), colori. *Indicatori aggiuntivi*: setpoint, limiti consigliati… da un tag o con valore fisso, ognuno con etichetta (in legenda col suo valore), colore e forma (triangolo sulla scala, lancetta sottile, tacca lunga, pallino). Fuori scala la lancetta si ferma all'estremo. |
| **Pulsante macro** | esegue una macro del progetto (vedi sotto), chiedendo la conferma impostata nella macro; mentre la macro è in corso prende il "colore in esecuzione" e ignora altri click. Un tag Bool facoltativo lo colora quando vale TRUE (es. lo stato che la macro comanda). |
| **Pulsante ricetta** | salva con un nome i valori attuali dei tag di una ricetta (*Salva*), oppure ne sceglie una salvata, mostra il confronto con i valori attuali e la scrive nei tag (*Carica*). Vedi **Ricette** più sotto. |
| **Pulsante log / storico** | apre la finestra *Log e storico* sulla scheda scelta; con un tag e la scheda storico mostra subito i dati registrati di quel tag. Funziona anche nell'accesso remoto: lo storico (con esportazione CSV) per tutti gli utenti, i file di log solo per gli operatori. |
| **Multistato** | un tag numerico (Int, Word, DInt, Bool…) mostrato come uno degli stati programmati: per ogni stato valore, testo, colore di fondo, colore testo, colore bordo, immagine di fondo e lampeggio. Uno stato può valere per *tutti gli altri valori* (es. `Stato {value}?`). Nell'editor: *Aggiungi*, *Duplica* (copia lo stato selezionato con il valore successivo), *Copia su tutti* (porta aspetto, o aspetto e testo, dello stato selezionato su tutti gli altri, da ritoccare poi uno per uno). |
| **Telecamera** | immagini di una telecamera IP di `cameras.yaml`: istantanea JPEG ricaricata a intervalli o flusso MJPEG, con titolo e ora sovrimpressi, «Segnale assente» se non arrivano immagini nuove, clic = finestra ingrandita. Le immagini si leggono solo mentre l'oggetto è visibile. |
| **Trend** | una o più serie (tag e colore), intervallo scelto dall'operatore (1 min … 24 h), cursore con ora e valori sotto il mouse, linee interrotte quando la qualità non è GOOD, tag booleani a gradino. |

Testo, immagini e multistato in esercizio non intercettano i click: i comandi sottostanti restano utilizzabili.
Tutti i pulsanti (comando, pagina, macro, ricetta, log / storico) hanno l'opzione *Trasparente
(solo area di click)*: senza fondo né bordo, con il testo solo se scritto nell'etichetta e una
velatura del colore attivo quando sono attivi, per rendere cliccabile una parte di un'immagine.
Le forme con il *Tocco* ricevono il click solo dentro il disegno (anche se trasparenti), così un
poligono invisibile fa da area di click di forma qualsiasi; il selettore dei colori ha il canale
*Alpha* per i colori semitrasparenti.
I file scelti fuori dalla cartella del progetto possono essere copiati in `config/images/`, così
il progetto resta trasferibile; nel JSON i percorsi sono relativi alla cartella del progetto.

**Forme grafiche e animazioni.** *Rettangolo* (angoli arrotondati), *Ellisse / cerchio*,
*Poligono* e *Linea* servono a disegnare sinottici dinamici. Hanno riempimento, colore e spessore
del bordo, tratto (continuo, tratteggiato, punteggiato), opacità; la linea anche le frecce. I
vertici di poligono e linea si modificano nelle proprietà trascinandoli (doppio click aggiunge,
tasto destro toglie), oppure si parte da una forma pronta (triangolo, rombo, esagono, stella,
freccia, valvola…); seguono il riquadro, quindi ridimensionando l'oggetto la forma si adatta.
La *Linea* si disegna sulla pagina dal punto iniziale al finale (trascinando o con due clic;
Maiusc = 0/45/90°, Ctrl = senza griglia, Esc annulla); selezionando una linea o un poligono i
vertici si trascinano direttamente sulla pagina e il riquadro si adatta.
Nella scheda *Animazioni* ogni animazione si attiva e si lega a un tag:

| Animazione | Effetto |
|---|---|
| Colore | soglie di valore, ognuna con riempimento, bordo e lampeggio (Bool: 0 / 1) |
| Riempimento | riempie la forma in proporzione al valore, in una delle quattro direzioni |
| Posizione orizzontale / verticale | sposta l'oggetto di N pixel tra il valore minimo e il massimo |
| Larghezza / altezza | dimensione in % di quella disegnata, con il bordo fermo a scelta |
| Rotazione | angolo da… a… con centro di rotazione impostabile |
| Tocco | al click esegue una macro o apre una pagina |

In modifica le forme si spostano e ridimensionano come gli altri oggetti e restano come
disegnate; le animazioni agiscono in esercizio. Un'animazione con il tag senza valore valido resta
ferma sul disegno, quella di colore diventa grigia. Senza *Tocco* le forme non intercettano i
click. Insieme alla *Visibilità in esercizio* (nascondi / disattiva da tag) coprono le animazioni
tipiche di un sinottico.

**Macro.** *Modifica → Macro…* (Ctrl+M) apre l'editor: a sinistra le macro, a destra nome,
conferma, evento e passi, con i tag scelti dall'elenco del progetto. Passi disponibili: *Scrivi
valore* (un valore o il valore di un altro tag), *Inverti* (Bool), *Somma al valore*, *Impulso*
(TRUE, attesa, FALSE), *Attendi* (ms), *Attendi condizione* (con tempo massimo), *Se… allora…
altrimenti*, *Apri pagina*, *Apri finestra pop-up* (con i parametri), *Chiudi finestra pop-up*,
*Salva ricetta*, *Carica ricetta* (con un nome fisso, o vuoto per farlo scegliere all'operatore),
*Messaggio* (barra di stato), *Esegui macro*, *Termina macro*. Le
condizioni confrontano un tag con un valore o con un altro tag (= ≠ < ≤ > ≥) e uniscono più
confronti con E (tutte vere) oppure O (almeno una). Una macro si avvia:
- da un **Pulsante macro**;
- da un **evento**: la condizione dell'evento passa da falsa a vera (all'avvio dell'HMI una
  condizione già vera non la fa partire);
- dall'**apertura o chiusura di una pagina** (*Proprietà pagina*: macro all'apertura / alla chiusura);
- da un'altra macro, o con *▶ Esegui ora* nell'editor per provarla.

Eventi e macro di pagina valgono solo in esercizio. Le macro girano senza bloccare l'HMI; una
macro già in corso non riparte. Un errore (tag non scrivibile, valore non valido, attesa scaduta)
la ferma e compare nella barra di stato; i passi già eseguiti restano eseguiti. Interrotta durante
un impulso (chiusura dell'HMI), il tag viene comunque riportato a FALSE. Nel JSON le macro stanno
in `macros` (formato descritto in `src/hmi/macros.py`), le macro di pagina in `on_open`/`on_close`.

**Telecamere.** *Modifica → Telecamere…* gestisce `config/cameras.yaml` (chiave `cameras_file` di
plant.yaml): nome, indirizzo dell'istantanea JPEG o del flusso MJPEG (`sim` = immagine simulata),
modo, intervallo, utente e password (Basic o Digest; anche `${VARIABILE}`), timeout, verifica del
certificato HTTPS; *Prova* legge e mostra subito un'immagine. Il progetto HMI nomina solo la
telecamera. Ogni processo (HMI, accesso remoto) legge ogni telecamera con un solo thread, avviato
alla prima richiesta e fermato dopo 15 s senza richieste. Nell'accesso remoto il browser chiede
l'ultima immagine a `/api/camera` (sessione richiesta, solo telecamere usate dal progetto, al
massimo 2 al secondo, senza prolungare la sessione); indirizzo e password restano sul server.
L'accesso remoto ricarica `cameras.yaml` quando l'HMI lo salva. RTSP non ancora supportato.

**Ricette.** Una ricetta è un insieme di tag i cui valori si salvano con un nome (es. il formato
«Vasetto 250 g») e si reimpostano in seguito. *Modifica → Ricette…* (Ctrl+R, in modalità modifica)
crea le ricette e sceglie i tag dall'elenco della tabella tag, con filtro e selezione dei tag
visibili; si possono includere anche tag di sola lettura, salvati come riferimento ma non riscritti.
In esercizio:
- **Salva** (pulsante ricetta con azione *save*): mostra i valori attuali e chiede il nome; un nome
  già esistente si sovrascrive dopo conferma. I tag senza un valore valido non vengono salvati.
- **Carica** (azione *load*): elenca le ricette salvate dalla più recente, confronta valori salvati
  e attuali (in arancione quelli diversi) e, dopo la conferma, li scrive nei tag. Ogni valore è
  controllato sul tipo del tag; quelli non validi, mancanti o non scrivibili vengono segnalati e
  lasciati com'erano. Dalla stessa finestra si elimina una ricetta salvata.
- Dalle **macro**: passi *Salva ricetta* / *Carica ricetta* con un nome fisso (es. una ricetta di
  sicurezza caricata da un evento) o vuoto, per far scegliere l'operatore (se annulla, la macro
  finisce lì senza errore).
- Dall'**accesso remoto** (solo operatori): il pulsante ricetta apre le stesse finestre nel browser
  (nome con l'elenco dei salvataggi; scelta, confronto e conferma prima di caricare). Il server
  controlla ogni valore come una scrittura remota e registra salvataggi e caricamenti in
  `remote_audit.log`. Nelle macro avviate da remoto i passi ricetta funzionano solo con un nome fisso.

I valori stanno in file JSON leggibili, uno per nome, in `config/ricette/<id ricetta>/<nome>.json`:
si copiano tra impianti o si salvano insieme al progetto. Le ricette (nome e tag) stanno nel
progetto alla chiave `recipes` (formato in `src/hmi/recipes.py`).

**Finestre pop-up parametriche.** Una pop-up è una pagina piccola che si apre sopra le altre e resta
sopra l'HMI (non sopra le altre applicazioni; si riduce a icona insieme all'HMI). Si chiude con la X, con Esc o con il passo macro *Chiudi finestra pop-up*. Serve a
non duplicare i comandi: invece di due pulsanti marcia/arresto per ogni motore, si disegna una
sola pop-up «Motore» e la macro che la apre le passa i tag del motore scelto.
- **Crearla:** *Pagina → Nuova finestra pop-up…* (Ctrl+Maiusc+N), 400 × 300 px, oppure
  *Proprietà pagina → Finestra pop-up* su una pagina esistente.
- **Renderla parametrica:** negli oggetti si scrive il parametro fra graffe al posto del tag (tag
  `{start}`, anche come parte di un nome: `{m}_Start`) e nei testi (titolo «Motore {nome}»,
  etichette). *Proprietà pagina* elenca i parametri usati. `{value}` e `{unit}` restano il valore
  e l'unità del tag nei testi, non sono parametri.
- **Aprirla:** con il passo macro *Apri finestra pop-up*. Si sceglie la pop-up e, per ogni
  parametro, il nome di un tag (`M1_Start`) o un testo (`1`, `Pompa nord`). Si apre anche con un
  pulsante pagina o un tocco, ma senza parametri.
- **Macro della pop-up:** i pulsanti macro della pop-up, e le sue macro di apertura e chiusura,
  ricevono gli stessi parametri. Una macro con *Impulso* su `{start}` comanda quindi il motore
  della finestra da cui parte. Una stessa macro può girare insieme per motori diversi.
- **Più finestre:** pop-up con parametri diversi si aprono in finestre separate (motore 1 e motore
  2 insieme); con gli stessi parametri la finestra già aperta torna in primo piano.
- **In modifica:** le pop-up hanno una scheda segnata con ⧉ e si disegnano come le altre pagine.
  In esercizio la scheda non c'è; passando in modifica le pop-up aperte si chiudono.
- **Controlli:** la verifica del progetto segnala i parametri non passati e i tag inesistenti
  dopo la sostituzione.

**Pagine protette da password.** Per riservare un'area dell'impianto a personale
specializzato: *Proprietà pagina → Protezione → Chiedi una password per aprire la pagina*. Le opzioni:
- password (almeno 4 caratteri; di sole cifre per usarla con il tastierino a schermo dei pannelli touch);
- *Sblocco valido dopo l'uscita*: per quanti minuti, lasciata la pagina, non si richiede
  la password. Il valore predefinito è 5; *chiedi ogni volta* = 0.

Funzionamento:
- **Scheda e pagina bloccata:** la scheda è segnata con 🔒. In esercizio la pagina mostra la
  richiesta di password, con il tastierino, al posto del contenuto. La macro d'apertura parte
  solo dopo lo sblocco.
- **Pop-up protette:** la password è chiesta in una finestra prima dell'apertura.
- **Blocca subito tutto:** *Visualizza → Blocca pagine protette* (Ctrl+L), per esempio a fine turno.
- **Tentativi sbagliati:** dopo 5 tentativi errati di fila si attende 60 s. Sblocchi e
  tentativi sono nel log dell'HMI.
- **Salvataggio:** nel progetto si salva solo l'hash della password (PBKDF2-SHA256 con sale).
  Una password scritta in chiaro nel file del progetto è rifiutata al caricamento.
- **Password di modifica:** *Impostazioni → Password della modalità modifica…* (in modifica)
  protegge l'ingresso in modalità modifica e *File → Apri progetto*. Senza di essa chiunque
  potrebbe entrare in modifica e togliere la protezione alle pagine. Si salva con il progetto.
- **Accesso remoto:** le pagine protette chiedono la stessa password anche nel browser. Il server
  manda gli oggetti della pagina e accetta i suoi comandi solo dopo lo sblocco, che vale per
  quel solo utente. Tentativi e sblocchi sono in `remote_audit.log` (`page_unlock`).
- **Limiti:**
  - la protezione riguarda le pagine e i loro comandi, non i dati;
  - i valori dei tag restano consultabili con *Log e storico*;
  - chi ha accesso ai file del PC può modificare il progetto;
  - le immagini delle pagine protette restano scaricabili dall'accesso remoto, a chi ne conosce il nome.

**Storico dei trend.** All'apertura un trend mostra i valori ricevuti dall'avvio dell'HMI
(fino a 20 000 campioni per tag) e chiede a MariaDB i dati più vecchi della tabella `tag_log`,
in un thread separato. Oltre ~1200 punti per serie i dati vengono mediati per intervalli di
tempo. Sono disponibili solo i tag registrati dal logger. Se il database non è raggiungibile il
trend mostra "storico non disponibile" e continua in tempo reale. Configurazione: `hmi.history`
e `hmi.database` in `plant.yaml` (credenziali della sezione `mariadb`, sovrascrivibili).

**Allarmi.** L'HMI valuta gli allarmi della tabella tag: un nuovo allarme apre il pannello
*Allarmi* in basso (anche da Visualizza → Allarmi, F8, o dal contatore nella barra di stato), con
gli allarmi attivi e quelli rientrati da riconoscere, il pulsante *Riconosci* e lo storico della
sessione. Le soglie numeriche usano l'isteresi `alarm_deadband`. Nella barra di stato c'è anche
lo stato di ogni connessione.

Un widget con tag in qualità non GOOD (PLC scollegato, nodo inesistente) è mostrato in grigio
con un badge `!`; il tooltip ne spiega il motivo.

## Accesso remoto

Istruzioni per gli utenti e per l'amministratore: [docs/Manuale_accesso_remoto.md](docs/Manuale_accesso_remoto.md).

Un servizio separato (`python -m web_remote`) mostra le pagine del progetto HMI in un browser o
come app installata (PWA: «Aggiungi a schermata Home» / «Installa app»). Serve solo in esercizio:
le pagine si ridisegnano nel browser dal progetto e dai valori dei tag, e il servizio non ha
bisogno che l'HMI locale sia aperta (si collega ai PLC da sé, come l'HMI). Se il progetto cambia
sul disco, i browser collegati lo ricaricano.

**Messa in servizio.**

1. In `plant.yaml`, sezione `remote`: `enabled: true` e le reti ammesse (`allow`).
2. Creare gli utenti. Ognuno inquadra il codice QR con un'app di autenticazione (Google o
   Microsoft Authenticator, FreeOTP, Aegis…):
   ```bash
   python -m web_remote utenti aggiungi mario --ruolo operatore
   python -m web_remote utenti aggiungi vera                      # visualizzatore
   ```
3. Avviare il servizio con `python -m web_remote`, poi aprire `https://<indirizzo>:8443`.
   - Senza un certificato configurato se ne genera uno autofirmato (`config/remote_tls/`).
   - Il browser lo segnala la prima volta: confrontare l'impronta con quella indicata da
     `python -m web_remote certificato`.
   - Per un uso stabile conviene un certificato della propria CA (`certificate`, `private_key`).

**Ruoli.**

- *Visualizzatore*: vede pagine, valori, trend e allarmi; non comanda nulla.
- *Operatore*: inoltre usa pulsanti, inserimenti numerici, macro e pulsanti ricetta. Prima del comando chiede le
  stesse conferme dell'HMI.

Da remoto partono solo le macro avviate da un pulsante o da un tocco. Gli eventi e le macro di
apertura e chiusura delle pagine restano dell'HMI locale. Il riconoscimento degli allarmi resta
sull'HMI locale.

**Sicurezza.**

- Trasporto e intestazioni:
  - solo HTTPS, con TLS 1.2 o superiore;
  - HSTS e una Content-Security-Policy senza script inline;
  - pagina non incorporabile in altri siti, nessun Referer inviato.
- Rete:
  - richieste accettate solo dalle reti in `allow`; per impostazione predefinita le reti private
    e la VPN, rifiutato tutto il resto;
  - **non** esporre la porta direttamente su Internet: usare una VPN, oppure un proxy inverso
    con `trusted_proxies`.
- Login:
  - username, password (almeno 12 caratteri, salvata in hash scrypt) e codice TOTP, obbligatorio
    per tutti;
  - la risposta è sempre generica e ritardata;
  - dopo `lockout.attempts` errori, utente e IP restano bloccati per `lockout.minutes`;
  - un codice TOTP non si può riusare.
- Sessione:
  - cookie `__Host-` Secure, HttpOnly, SameSite=Strict;
  - token anti-CSRF sulle richieste e sul WebSocket, con controllo dell'origine;
  - uscita automatica dopo `idle_minutes` senza azioni dell'utente e dopo `max_session_hours`;
  - se cambiano password, TOTP o ruolo, o se l'utente è disattivato, le sessioni aperte si
    chiudono entro pochi secondi.
- Comandi:
  - il browser indica solo pagina, oggetto e azione; il server ricava il tag dalla definizione
    dell'oggetto;
  - il server controlla il ruolo, che l'oggetto non sia nascosto o disattivato, che il tag sia
    scrivibile e che il valore rispetti i limiti;
  - un tasto a pressione mantenuta torna a FALSE al rilascio, alla disconnessione o dopo 10 s.
- Registro: ogni accesso (anche fallito), comando, comando rifiutato e uscita va in
  `logs/remote_audit.log` (JSON, una riga per evento) con utente, IP e ora.
- File: si servono solo le immagini usate dal progetto.
- Cache dell'app: l'app installata conserva solo l'interfaccia, mai dati o credenziali.

## Licenze e attivazione

Ogni copia si attiva **senza Internet** con una licenza firmata (Ed25519) legata al PC.

1. Il cliente legge il **codice richiesta** del suo PC: HMI → Info → Attivazione licenza
   (pulsante Copia), oppure `scada licenza`. Es. `SL1-QSBX-GA4W-7IZC-L3L2-3AJF-UV5P`.
   Il codice è l'impronta di tre identificativi (Windows: MachineGuid, numero di serie del disco
   di sistema, nome del computer); la licenza resta valida se ne cambia uno su tre.
2. Il fornitore emette la licenza con il generatore (progetto separato, che custodisce la chiave
   privata): seriale, dati del cliente (codice, ragione sociale, indirizzo, e-mail, telefono),
   edizione, limiti, opzioni, eventuale scadenza o monte ore.
3. Il cliente incolla il testo o importa il file `.lic` nella stessa finestra (oppure
   `scada licenza attiva file.lic`). La licenza è salvata in `config/licenza.lic`: l'HMI la
   applica subito, il daemon entro pochi secondi, l'accesso remoto al riavvio.

Lo SCADA contiene solo la chiave **pubblica** (`PUBLIC_KEY` in `scada_core/licensing.py`):
può verificare le licenze ma non crearle. Una licenza modificata, di un altro PC o illeggibile
viene rifiutata e lo SCADA resta in demo.

| | Demo (senza licenza) | Sviluppo | Runtime |
|---|---|---|---|
| Esecuzione, allarmi, trend, log | sì | sì | sì |
| Editor (pagine, tag, macro, ricette), apri/salva progetto | sì | sì | no |
| Comunicazione con i PLC | **no: dati simulati** | sì¹ | sì¹ |
| Accesso remoto, storico, ricette | sì | opzioni della licenza | opzioni della licenza |
| Limite di tag / pagine | nessuno | facoltativo | facoltativo |
| Scadenza o monte ore | nessuno | facoltativo | facoltativo |

¹ Se il progetto supera i limiti di tag o pagine della licenza, la comunicazione con i PLC si
disattiva (dati simulati) e l'HMI lo segnala in rosso; l'editor non crea pagine oltre il limite.

- **Runtime**: niente modalità modifica né apri/salva progetto; utenti remoti e cartella dei log
  restano configurabili (menu Modifica → Gestione remota, Impostazioni).
- **Licenze a tempo**: la data di riferimento è la più recente tra l'orologio del PC e l'ultima
  vista (`config/licenza.stato`, sigillato con HMAC): spostare indietro l'orologio non allunga la
  licenza. Le ore contano il tempo in cui almeno un componente (HMI, daemon, accesso remoto) è
  acceso. Alla scadenza si torna in demo, senza fermare l'impianto.
- **Mai dati simulati nello storico**: se i PLC non sono consentiti il daemon non registra su
  MariaDB e `python -m tag_logger` non parte.
- I file `config/licenza.*` non sono copiati nei pacchetti Windows (`windows/build.sh`).
- Limiti noti: la verifica è nel codice Python, che un esperto può modificare; la firma impedisce
  di *creare* licenze, non di aggirare il controllo. Il deterrente è il seriale, che lega ogni copia
  a un cliente. Cancellare `licenza.stato` azzera il monte ore (non la data di scadenza già
  superata se il file c'è): per le prove a tempo conviene la data di scadenza.

## Estendere

- **Nuovo driver** (Modbus, S7 nativo, altro server): per un protocollo a polling, sottoclasse di
  `PollingTagSource` (`plc_daemon/polling.py`) che implementa `_open/_close/_read/_write`
  (riconnessione, gruppi di polling e notifiche sono già gestiti); altrimenti sottoclasse di
  `BaseTagSource` che implementa `start/stop/read_tag/write_tag` e chiama `self._dispatch(TagValue)`.
  Poi `register_connection_driver()` e `register_driver()`.
- **Nuovo widget**: sottoclasse di `HmiWidget` con `type_name`, decorata con `@register_widget`,
  che implementa `build()` e `on_value()`; poi importarla in `hmi/widgets/__init__.py`.
  Per palette e dialogo proprietà dichiarare `display_name`, `default_size`, `tag_kind`
  (`any`/`bool`/`numeric`), `needs_writable` e `props_schema` (tuple di `PropDef`).
- **Info, licenza ed EULA**: il menu *Info* dell'HMI (F1) mostra versione, autore, contatti,
  ambiente (versioni delle librerie, copiabili per l'assistenza), licenza ed EULA. I testi sono in
  `src/hmi/legal/licenza.txt` ed `eula.txt` (copiati anche nel pacchetto Windows come
  `LICENZA.txt` ed `EULA.txt`), con i testi completi di GNU LGPL v3 e GPL v3 delle librerie di
  terze parti (`lgpl-3.0.txt`, `gpl-3.0.txt`, cartella `licenze` su Windows); autore e contatti in
  `src/hmi/about.py`.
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
pytest                    # 357 test (quelli del servizio remoto richiedono aiohttp); l'HMI gira offscreen (QT_QPA_PLATFORM=offscreen)
SCADA_TEST_MARIADB=mysql://user:pwd@127.0.0.1:3306/scada_test pytest -m mariadb   # integrazione DB reale
```

I test OPC UA avviano un server asyncua in-process e verificano lettura, scrittura, protezione
dei tag non scrivibili, subscription, tag inesistenti e riconnessione dopo il riavvio del server.
Il driver Omron è provato contro un PLC FINS simulato (UDP e TCP); il driver Rockwell con una
pycomm3 finta; Modbus contro un dispositivo simulato (TCP, RTU su TCP e una pyserial finta);
CAN e CANopen su un bus simulato con un nodo CANopen (SDO accelerati e segmentati, PDO,
heartbeat, NMT, SYNC). Nessuno è ancora stato provato su hardware reale.

## Limiti dell'MVP

- HMI, daemon e logger condividono i dati *in-process*: l'HMI apre una propria connessione OPC UA
  al PLC (l'S7-1500 regge più sessioni). Un'IPC tra processi (es. un daemon che ridistribuisce
  i valori) si può aggiungere come nuova `TagSource` senza toccare HMI e logger.
- L'editor non ha annulla/ripristina né selezione multipla.
- Gli allarmi sono valutati dall'HMI e lo storico allarmi vale per la sessione: non sono ancora
  registrati su DB dal daemon, né riconosciuti in modo condiviso tra più postazioni.
- Driver disponibili: OPC UA, Rockwell EtherNet/IP, Omron FINS, Modbus TCP/RTU, CAN, CANopen e
  simulato. CANopen non legge file EDS né configura la mappatura dei PDO (si fa con il tool del
  costruttore); Modbus ASCII non è supportato. Per Omron NJ/NX l'accesso per nome di variabile
  (CIP) non c'è ancora: si usano le variabili mappate in memoria. La navigazione degli indirizzi
  c'è solo per OPC UA (per gli altri driver gli indirizzi si scrivono o si importano da Excel); le
  modifiche multiple si fanno con esporta → Excel → importa.
- Il trend non ha zoom né scorrimento nel passato oltre l'intervallo scelto, né esportazione dei dati.
- La scrittura dall'HMI locale non ha autenticazione operatore né audit su DB (le scritture vanno
  nel log applicativo); quelle da accesso remoto sono autenticate e registrate in `remote_audit.log`.
- L'accesso remoto non riconosce gli allarmi e non modifica il progetto; i trend mostrano lo
  storico MariaDB e i valori ricevuti dall'avvio del servizio.
- Log e storico da remoto: i file si scelgono solo dall'elenco della cartella dei log (mai un
  percorso), se ne leggono al massimo l'ultimo 1 MB e 3000 righe; lo storico al massimo 20000
  record per ricerca. Ogni consultazione è registrata in `remote_audit.log` (`log_view`, `history_query`).

## Licenza

Software proprietario, licenza d'uso commerciale. Copyright (c) 2026 Frederic Alfano. Tutti i
diritti riservati. Termini: [Licenza](src/hmi/legal/licenza.txt) ed [EULA](src/hmi/legal/eula.txt).
Le librerie di terze parti (tra cui Qt/PySide6, asyncua e python-can sotto LGPL) restano soggette
alle rispettive licenze, elencate al punto 12 della Licenza; i testi completi della GNU LGPL v3
e della GNU GPL v3 sono in `src/hmi/legal/`.
