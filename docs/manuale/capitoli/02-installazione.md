# Installazione

## Installazione su Windows

Il pacchetto di installazione contiene già Python 3.12 e tutte le librerie: l'installazione
funziona **senza Internet** e **senza diritti di amministratore**.

### Contenuto del pacchetto

| File o cartella | Contenuto |
|---|---|
| `installa.bat` | installazione e aggiornamento |
| `scada.bat` | comandi da riga di comando (avvio, arresto, stato, log) |
| `disinstalla.bat` | toglie icone e avvio automatico |
| `LEGGIMI.txt` | istruzioni brevi |
| `MANUALE_UTENTE.pdf` | questo manuale |
| `MANUALE_ACCESSO_REMOTO.txt` | istruzioni per gli utenti dell'accesso remoto |
| `LICENZA.txt`, `EULA.txt`, `licenze\` | condizioni d'uso e licenze delle librerie |
| `config\` | progetto d'esempio: connessioni, tag, pagine, impostazioni |
| `sql\` | script per creare il database |
| `pacchetti\`, `python\` | librerie e installer di Python |

### Procedura

1. **Estrai lo zip** (tasto destro sul file › *Estrai tutto…*). `installa.bat` non funziona se lo
    si apre dall'interno dello zip.
2. **Copia la cartella** dove vuoi tenere il programma, per esempio `C:\SCADA`. Evita le cartelle
    sincronizzate (OneDrive, Dropbox): i log cambiano di continuo.
3. **Doppio clic su `installa.bat`.**
    - Si apre il contratto di licenza (EULA) nel Blocco note: per proseguire bisogna accettarlo
     scrivendo `SI` nella finestra dell'installazione.
    - Se Python 3.12 non c'è, viene installato per l'utente corrente (qualche minuto).
    - Viene creato l'ambiente `.venv` con tutte le librerie, prese dalla cartella `pacchetti`.
    - Vengono create l'icona **SCADA** sul desktop e il menu **Start › SCADA**.
    - Alla fine l'installazione prova i comandi con `scada status`.
4. Al primo avvio Windows può mostrare «Windows ha protetto il PC»: *Ulteriori informazioni* ›
    *Esegui comunque*.

Tutto ciò che compare nella finestra dell'installazione viene salvato in
`logs\installazione.log`: in caso di problemi è il file da inviare all'assistenza.

::: nota
**Opzioni di installazione**, da una finestra *cmd* aperta nella cartella del programma:

- `installa.bat -AvvioAutomatico`: avvia SCADA all'accesso dell'utente (PC di impianto);
- `installa.bat -AccettaEula`: installazione senza domande (vale come accettazione dell'EULA).
:::

### Prima prova senza PLC

Menu **Start › SCADA › SCADA - Demo (PLC simulato)**. Si apre l'HMI con il progetto d'esempio e
due PLC simulati: si possono provare comandi, allarmi e trend senza nessun collegamento. In
questa modalità niente viene scritto nel database.

### Voci del menu Start

| Voce | Effetto |
|---|---|
| SCADA - Avvia | avvia acquisizione, registrazione e HMI |
| SCADA - Modifica pagine | apre l'HMI direttamente in modalità modifica |
| SCADA - Demo (PLC simulato) | PLC simulati, nessun database |
| SCADA - Arresta | ferma tutti i componenti in modo ordinato |
| SCADA - Stato | processi attivi, PLC e database raggiungibili |
| SCADA - Log | mostra i log in tempo reale |
| SCADA - Gestione remota | utenti e servizio dell'accesso remoto |
| Cartella SCADA | apre la cartella del programma |

### Aggiornamento

Per aggiornare un impianto già installato si usa il pacchetto **di solo aggiornamento**
(`scada-lite-windows-aggiornamento.zip`): non contiene la cartella `config`, quindi progetto,
tag, connessioni, impostazioni, utenti remoti e ricette restano come sono.

1. Ferma SCADA (menu *SCADA - Arresta*, oppure `scada stop`).
2. Salva una copia della cartella `config`.
3. Copia il contenuto del pacchetto sopra la cartella del programma (*Sostituisci i file*).
4. Rilancia `installa.bat`.

::: attenzione
Con il pacchetto **completo** non sovrascrivere la cartella `config`: contiene il progetto
d'esempio e prenderebbe il posto del tuo.
:::

### Disinstallazione

`disinstalla.bat` toglie icone e avvio automatico; poi si può cancellare la cartella del
programma. Python 3.12 si rimuove da *Impostazioni › App*.

## Installazione su Linux

Dalla cartella del programma:

```
./installa.sh               # postazione completa
./installa.sh --verifica    # controlla soltanto che cosa manca
```

Lo script si può rilanciare quando si vuole: aggiorna solo ciò che serve.

- Mostra l'EULA e chiede di accettarla (si scrive `si`).
- Installa con il gestore di pacchetti del sistema (apt, dnf, zypper o pacman; chiede la password
  di sudo) le librerie grafiche per l'HMI e `can-utils`; se manca, anche Python 3.11 o successivo.
- Crea l'ambiente `.venv` con tutte le librerie e verifica che si importino.
- Aggiunge l'utente al gruppo `dialout`, necessario per le porte seriali (vale dal prossimo
  accesso).
- Crea le voci nel menu delle applicazioni (*SCADA - Avvia*, *Modifica pagine*, *Demo*,
  *Arresta*, *Log*).

| Opzione | Effetto |
|---|---|
| `--can can0:250000` | attiva l'interfaccia CAN `can0` a 250 kbit/s all'avvio e quando si collega l'adattatore (ripetibile per più interfacce) |
| `--avvio-automatico` | avvia SCADA all'accesso dell'utente |
| `--scarica DIR` / `--pacchetti DIR` | prepara i pacchetti su un PC con Internet, poi installa senza Internet |
| `--senza-sistema` | niente sudo: solo l'ambiente Python |
| `--accetta-eula` | accetta l'EULA senza chiedere |
| `--senza-menu` / `--rimuovi` | senza voci di menu / toglie menu, avvio automatico e servizi CAN |

Su Linux il comando è `./scada.sh` al posto di `scada`.

## Attivazione della licenza

L'attivazione non richiede Internet.

1. Nell'HMI apri **Info › Attivazione licenza** (oppure `scada licenza` da riga di comando) e
    leggi il **codice richiesta** di questo PC, per esempio `SL1-QSBX-GA4W-7IZC-L3L2-3AJF-UV5P`.
    Il pulsante *Copia* lo copia negli appunti.
2. Invia il codice al fornitore, che risponde con un file `.lic`.
3. Nella stessa finestra: **Importa file…** (oppure incolla il testo e premi *Attiva*). Da riga di
    comando: `scada licenza attiva C:\percorso\file.lic`.

La licenza è salvata in `config\licenza.lic` ed è valida solo su quel PC: l'HMI la applica subito,
l'acquisizione entro pochi secondi, l'accesso remoto al riavvio. La licenza resta valida se cambia
uno solo dei tre identificativi del PC (nome, disco di sistema, installazione di Windows); se si
cambia PC serve una nuova licenza.

Le licenze a tempo tornano in DEMO alla scadenza, senza fermare l'impianto. Spostare indietro
l'orologio del PC non allunga la licenza.

## Database MariaDB

Il database serve per lo **storico** (trend storici, consultazione dei valori registrati). Senza
database l'HMI funziona lo stesso: mancano solo la registrazione e i trend storici.

1. Installa MariaDB (anche su un altro PC della rete).
2. Crea database, utente e tabella con lo script `sql\bootstrap.sql`: le istruzioni sono
    all'inizio del file. Di solito basta:
    ```
    mariadb -u root -p < sql\bootstrap.sql
    ```
3. Indica indirizzo e credenziali in `config\ambiente.env` (vedi [Configurazione](#credenziali-e-indirizzi-ambienteenv)):
    ```
    DB_HOST=192.168.1.20
    DB_USER=scada_logger
    DB_PASSWORD=la-password-scelta
    ```

All'avvio il logger crea o aggiorna da solo le tabelle che mancano. Se il database non è
raggiungibile i valori restano in coda in memoria e vengono scritti appena torna disponibile.

## Avvio e comandi

Dal menu Start, oppure da una finestra *cmd* nella cartella del programma:

| Comando | Effetto |
|---|---|
| `scada start` | avvia acquisizione, registrazione e HMI (quelli già attivi non si duplicano) |
| `scada start --demo` | PLC simulati, nessun database |
| `scada start --edit` | HMI in modalità modifica |
| `scada start --no-hmi` | solo acquisizione e registrazione (server senza schermo) |
| `scada stop` | ferma tutto in modo ordinato, svuotando la coda del database |
| `scada restart` | riavvia (necessario dopo alcune modifiche di `plant.yaml`) |
| `scada status` | processi attivi, PLC e database raggiungibili |
| `scada logs [daemon\|hmi\|sim]` | log in tempo reale (Ctrl+C per uscire) |
| `scada remoto` | finestra *Gestione remota* |
| `scada licenza` | codice richiesta e licenza in uso |

## Porte di rete e firewall

Di solito non serve configurare nulla: le connessioni verso i PLC sono **in uscita**. Serve una
regola in entrata solo per l'accesso remoto e per l'ascolto UDP degli strumenti nautici.

| Porta | Protocollo | Direzione | Uso |
|---|---|---|---|
| 4840 | TCP | uscita | OPC UA (S7-1500 e altri server) |
| 44818 | TCP | uscita | Rockwell EtherNet/IP |
| 9600 | UDP o TCP | uscita | Omron FINS |
| 502 | TCP | uscita | Modbus TCP |
| 3306 | TCP | uscita | MariaDB |
| 8443 | TCP | **entrata** | accesso remoto (solo reti Privata e Dominio) |
| 10110 (esempio) | UDP | **entrata** | NMEA 0183 via UDP da gateway Wi-Fi o multiplexer |

Regola in entrata su Windows: *Windows Defender Firewall › Impostazioni avanzate › Regole
connessioni in entrata › Nuova regola › Porta › TCP 8443*, solo per i profili Privato e Dominio.

::: attenzione
Non aprire la porta dell'accesso remoto verso Internet sul router: da fuori si entra con la VPN.
:::

## Log

I log sono nella cartella `logs`. Conviene spostarli su un disco diverso da quello di sistema: in
modalità modifica, menu **Impostazioni › Cartella e opzioni dei log**. Lì si scelgono anche il
livello, la dimensione oltre cui si apre un nuovo file e per quanti giorni conservarli. L'HMI usa
subito la nuova cartella; gli altri componenti dopo `scada restart`.
