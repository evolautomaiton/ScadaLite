# Configurazione

## File di configurazione

Tutta la configurazione dell'impianto è nella cartella `config`. Per trasferire un progetto su un
altro PC basta copiare questa cartella (tranne i file indicati come «non copiare»).

| File | Contenuto | Come si modifica |
|---|---|---|
| `connections.yaml` | connessioni ai PLC e agli strumenti | HMI: *Modifica › Tag e connessioni*, scheda Connessioni |
| `tags.csv` (o `tags.xlsx`) | tabella tag | HMI: *Modifica › Tag e connessioni*; oppure Excel |
| `hmi_project.json` | pagine, oggetti, macro, ricette | HMI in modalità modifica |
| `plant.yaml` | impostazioni generali: database, log, OPC UA, accesso remoto, simulazione | editor di testo; alcune voci dall'HMI |
| `ambiente.env` | indirizzi dei PLC e password | editor di testo |
| `images\` | immagini usate dalle pagine | copiate dall'HMI quando si sceglie un'immagine |
| `ricette\` | valori salvati delle ricette | dall'HMI (pulsanti ricetta) |
| `licenza.lic` | licenza di questo PC | *Info › Attivazione licenza*; **non copiare** su un altro PC |
| `remote_users.yaml` | utenti dell'accesso remoto | *Gestione remota*; **non copiare** |

Quando l'HMI salva la tabella tag, la versione precedente resta in `tags.csv.bak`.
L'acquisizione controlla ogni 2 secondi tabella tag e connessioni: se cambiano, le ricarica da
sola. Una configurazione non valida viene segnalata nel log e resta in uso la precedente.

## Credenziali e indirizzi (ambiente.env)

Le password non vanno scritte nei file di configurazione ma in `config\ambiente.env`, un valore
per riga. Nei file di configurazione si richiamano con `${NOME}`, oppure `${NOME:-predefinito}`.

```
PLC_ENDPOINT=opc.tcp://192.168.0.1:4840
PLC_USER=scada
PLC_PASSWORD=password-del-plc
DB_HOST=192.168.1.20
DB_USER=scada_logger
DB_PASSWORD=password-del-database
```

Per esempio, in una connessione OPC UA si scrive `${PLC_PASSWORD}` nel campo *Password*.
L'installazione crea il file partendo da `ambiente.env.esempio`. Il file non è mai incluso nei
pacchetti di installazione.

## Impostazioni generali (plant.yaml)

`plant.yaml` è un file di testo commentato, diviso in sezioni. Le voci principali:

| Sezione | Contenuto |
|---|---|
| `tags_file`, `connections_file` | nomi della tabella tag e del file delle connessioni |
| `logging` | livello, cartella, dimensione dei file e giorni di conservazione dei log (si cambia anche dall'HMI: *Impostazioni › Cartella e opzioni dei log*) |
| `opcua` | impostazioni comuni delle connessioni OPC UA: certificati, sicurezza, riconnessione, intervalli |
| `mariadb` | indirizzo, utente, password e nome del database |
| `logger` | registrazione: attivazione, intervallo di scrittura, dimensione della coda, regole predefinite |
| `hmi` | progetto HMI e lettura dello storico per i trend |
| `remote` | accesso remoto: porta, reti ammesse, durata della sessione, blocco dopo tentativi errati |
| `mock` | comportamento dei valori simulati in DEMO |

Dopo una modifica di `plant.yaml` serve `scada restart`.

## Tag e connessioni

In modalità modifica, **Modifica › Tag e connessioni…** (Ctrl+Maiusc+T) apre l'editor dei tag e
delle connessioni.

### Connessioni

Nella scheda **Connessioni** si aggiunge una connessione per ogni PLC o rete di strumenti:
nome, driver, descrizione e impostazioni del driver (indirizzo IP, porta seriale, velocità…). Le
impostazioni di ogni driver sono descritte nel capitolo [Driver](#driver).

Il pulsante **Prova connessione** verifica subito il collegamento: per un PLC mostra modello e
firmware, per gli strumenti nautici elenca i messaggi e i dispositivi ricevuti in 2 secondi.

### Tabella tag

La scheda **Tag** elenca i tag con ricerca e filtro per connessione. Per ogni tag:

| Colonna | Obbligatoria | Significato |
|---|---|---|
| Nome (`name`) | sì | nome univoco, senza spazi (es. `Tank_Level`) |
| Connessione (`connection`) | no | connessione del tag; vuota = la prima |
| Indirizzo (`node_id`) | sì | indirizzo nel PLC, nella forma del driver (es. `HR100`, `D200`, `ns=3;s="DB_HMI"."Livello"`); per i tag calcolati la formula |
| Tipo (`data_type`) | sì | tipo di dato (tabella seguente) |
| Scrivibile (`writable`) | no | sì se l'HMI può scriverlo; predefinito no |
| Formula di scrittura (`write_formula`) | no | solo tag calcolati: `Destinazione = espressione con value` |
| Descrizione, unità | no | testi mostrati nell'HMI (l'unità compare accanto ai valori) |
| Polling (`poll_ms`) | no | aggiornamento del singolo tag in millisecondi; vuoto = quello della connessione |
| Registrazione (`log`) | no | `off`, `on_change` (a ogni variazione) o `periodic` (a intervalli) |
| Intervallo / banda morta | no | secondi per `periodic` / variazione minima per `on_change` |
| Allarme su (`alarm_on`) | no | tag Bool: allarme quando vale `true` (o `false`) |
| Soglia bassa / alta | no | tag numerici: allarme sotto la minima / sopra la massima |
| Isteresi (`alarm_deadband`) | no | di quanto il valore deve rientrare perché l'allarme si chiuda |
| Testo allarme | no | testo mostrato; vuoto = descrizione del tag |

Le altre colonne eventualmente presenti nel file vengono conservate.

**Tipi di dato.** Si possono usare i nomi Siemens o quelli OPC UA:

| Siemens | OPC UA | Valori |
|---|---|---|
| `Bool` | Boolean | vero / falso |
| `SInt` / `USInt` | SByte / Byte | −128…127 / 0…255 |
| `Int` / `UInt` (`Word`) | Int16 / UInt16 | −32768…32767 / 0…65535 |
| `DInt` / `UDInt` (`DWord`) | Int32 / UInt32 | interi a 32 bit |
| `LInt` / `ULInt` (`LWord`) | Int64 / UInt64 | interi a 64 bit |
| `Real` | Float | numero con virgola, 32 bit |
| `LReal` | Double | numero con virgola, 64 bit |
| `String` | String | testo |

**Importa ed esporta.** I pulsanti *Importa* ed *Esporta* leggono e scrivono file CSV o Excel.
Per le modifiche a molti tag conviene esportare, modificare in Excel e reimportare (*unisci* o
*sostituisci*). Il separatore `,` o `;` è riconosciuto da solo. Gli errori sono elencati tutti
insieme, con il numero di riga.

**Navigazione OPC UA.** Per le connessioni OPC UA, *Sfoglia…* accanto all'indirizzo mostra le
variabili del PLC come un albero (su un S7-1500: PLC › DataBlocksGlobal › blocco dati), con
tipo, accesso e valore attuale. La variabile scelta diventa l'indirizzo del tag, insieme a tipo
e scrivibilità. Con *Sfoglia OPC UA…* nella barra dei tag si creano più tag in una volta,
selezionando le variabili con Ctrl o Maiusc.

**Tag calcolati.** Per mostrare un valore convertito o calcolato (scalature, cambi di unità,
somme, stati) si crea una connessione con driver *Tag calcolati* e vi si aggiungono tag con una
formula al posto dell'indirizzo, es. `Tank_Raw * 0.1 + 2`. Sono tag come gli altri: si usano
nelle pagine, si registrano e generano allarmi. Formule e scrittura sono descritte nel capitolo
[Driver](#tag-calcolati).

**Salva e applica** controlla tutto (nomi, indirizzi secondo il driver, soglie), salva, ricarica
l'HMI senza riavvio e aggiorna nelle pagine i tag rinominati.

## Registrazione nel database

Si registrano solo i tag che hanno una regola nella colonna *Registrazione*:

- **on_change**: si registra il valore a ogni variazione; con una *banda morta* solo quando
  cambia almeno di quella quantità (utile per le misure che oscillano);
- **periodic**: si registra il valore ogni *intervallo* secondi, anche se non cambia.

I valori vanno nella tabella `tag_log` con l'ora in UTC (la conversione all'ora locale si fa solo
in visualizzazione). Non vanno registrati i tag di testo lunghi, come l'elenco dei bersagli AIS.

## Allarmi

Gli allarmi si definiscono nella tabella tag:

- tag **Bool**: *Allarme su* = `true` (allarme quando il tag è vero) o `false`;
- tag **numerici**: *Soglia bassa* e/o *Soglia alta*, con *Isteresi* per evitare che l'allarme
  si apra e chiuda di continuo vicino alla soglia.

Un nuovo allarme apre il pannello **Allarmi** in basso nell'HMI (anche da *Visualizza ›
Allarmi*, F8, o dal contatore nella barra di stato). Il pannello mostra gli allarmi attivi e
quelli rientrati da riconoscere, il pulsante **Riconosci** e lo storico della sessione. Nella
barra di stato c'è anche lo stato di ogni connessione.

## Il progetto HMI

### Modalità modifica

**Ctrl+E** passa dall'esercizio alla modifica e viceversa.
In modifica compaiono la palette degli oggetti a sinistra e la barra degli strumenti; i comandi
verso i PLC sono bloccati. **Ctrl+S** salva il progetto.

![L'HMI in modalità modifica: palette degli oggetti, barra degli strumenti, oggetto selezionato](img/finestra_modifica.png){.largo}

| Azione | Come |
|---|---|
| Aggiungere un oggetto | trascinarlo dalla palette sulla pagina, oppure doppio clic nella palette; tasto destro su un punto vuoto › *Aggiungi qui* |
| Spostare | trascinare; frecce = un passo di griglia, Maiusc+frecce = 1 pixel |
| Ridimensionare | trascinare l'angolo in basso a destra (aggancio alla griglia) |
| Proprietà | doppio clic sull'oggetto, tasto destro › *Proprietà…*, oppure Alt+Invio |
| Duplicare / eliminare | Ctrl+D / Canc |
| Ordine dei livelli (chi sta sopra) | tasto destro sull'oggetto, menu *Modifica* o barra degli strumenti: *Porta in primo piano* (Alt+Home), *Porta avanti* (Alt+PagSu), *Porta indietro* (Alt+PagGiù), *Porta sullo sfondo* (Alt+Fine) |
| Selezionare un oggetto coperto | tasto destro sull'oggetto che lo copre › *Seleziona oggetto qui sotto* |
| Deselezionare | Esc |

Nella finestra **Proprietà** di un oggetto si scelgono: id, **tag di riferimento** (elenco con
ricerca; un avviso segnala i tag non adatti all'oggetto), etichetta, posizione, dimensioni e le
proprietà del tipo di oggetto, descritte nel capitolo [Oggetti HMI](#oggetti-hmi). Un campo
vuoto significa «valore predefinito».

L'ordine dei livelli è quello salvato nel progetto: l'ultimo oggetto aggiunto sta sopra gli
altri, e selezionare o spostare un oggetto non lo porta in primo piano. *Avanti* e *Indietro*
lo fanno passare sopra o sotto il primo oggetto con cui si sovrappone.

### Pagine

Menu **Pagina**:

- **Nuova pagina…** (Ctrl+T): la inserisce dopo quella corrente, con le stesse dimensioni;
- **Sposta a sinistra/destra**, oppure trascinando la scheda;
- **Elimina pagina…**: avvisa se dei pulsanti pagina la usano;
- **Proprietà pagina** (Ctrl+P): titolo, dimensioni in pixel (con formati comuni da 800×480 a
  1920×1080), colore e immagine di sfondo, adattamento allo schermo, macro di apertura e
  chiusura, protezione con password.

**Adatta allo schermo.** In esercizio la pagina si adatta alla finestra: *Adatta* mantiene le
proporzioni (bande ai lati), *Estendi* riempie la finestra, *Nessuno* la lascia a dimensione
reale con le barre di scorrimento. **F11** passa a schermo intero (pannelli operatore).

![L'HMI in esercizio sul progetto d'esempio](img/finestra_esercizio.png){.largo}

### Visibilità in esercizio

Nelle proprietà di ogni oggetto, **Nascondi se** e **Disattiva se** collegano l'oggetto a un tag
Bool:

- *nascosto*: l'oggetto sparisce;
- *disattivato*: l'oggetto resta visibile, velato, e non accetta comandi.

Se il tag non ha un valore valido, l'oggetto nascondibile resta visibile e quello disattivabile
resta disattivato: nessun comando senza sapere se è permesso.

### Finestre pop-up

Una pop-up è una pagina piccola che si apre sopra le altre. Serve a non duplicare i comandi: si
disegna una sola pop-up «Motore» e la macro che la apre le passa i tag del motore scelto.

1. **Crearla:** *Pagina › Nuova finestra pop-up…* (Ctrl+Maiusc+N).
2. **Renderla parametrica:** negli oggetti si scrive il parametro fra graffe al posto del tag
    (`{start}`, oppure `{m}_Start`) e nei testi (titolo «Motore {nome}»).
3. **Aprirla:** con il passo macro *Apri finestra pop-up*, indicando per ogni parametro un tag
    (`M1_Start`) o un testo (`Pompa nord`).

Si chiude con la X, con Esc o con il passo macro *Chiudi finestra pop-up*. Pop-up con parametri
diversi si aprono in finestre separate.

### Macro

**Modifica › Macro…** (Ctrl+M). Una macro è una sequenza di passi:

| Passo | Effetto |
|---|---|
| Scrivi valore | scrive un valore, o il valore di un altro tag |
| Inverti | inverte un tag Bool |
| Somma al valore | aggiunge una quantità al valore attuale |
| Impulso | TRUE, attesa, FALSE |
| Attendi / Attendi condizione | pausa in ms / attesa di una condizione, con tempo massimo |
| Se… allora… altrimenti | passi diversi secondo una condizione |
| Apri pagina, Apri / Chiudi finestra pop-up | navigazione |
| Salva ricetta / Carica ricetta | con un nome fisso, o scelto dall'operatore |
| Messaggio | testo nella barra di stato |
| Esegui macro / Termina macro | richiama un'altra macro / si ferma |

Le condizioni confrontano un tag con un valore o con un altro tag (= ≠ < ≤ > ≥), anche più
confronti uniti con E oppure O. Una macro parte da un **pulsante macro**, da un **evento** (la
condizione passa da falsa a vera), dall'**apertura o chiusura di una pagina**, da un'altra macro,
oppure con **▶ Esegui ora** nell'editor per provarla. Un errore ferma la macro e compare nella
barra di stato.

### Ricette

Una ricetta è un insieme di tag i cui valori si salvano con un nome (es. «Vasetto 250 g») e si
reimpostano in seguito. **Modifica › Ricette…** (Ctrl+R) crea le ricette e ne sceglie i tag.

- **Salva**: il pulsante ricetta mostra i valori attuali e chiede il nome.
- **Carica**: elenca le ricette salvate, mostra il confronto con i valori attuali (in arancione
  quelli diversi) e, dopo la conferma, scrive i valori nei tag.

I valori sono salvati in file leggibili in `config\ricette`, che si possono copiare tra impianti.

### Telecamere

**Modifica › Telecamere…** elenca le telecamere usate dall'oggetto [Telecamera](#telecamera); sono
salvate in `config\cameras.yaml`, fuori dal progetto HMI, così indirizzi e password non arrivano
mai ai browser dell'accesso remoto.

| Campo | Significato |
|---|---|
| Nome | quello scelto negli oggetti (lettere, cifre, `_ . -`) |
| Indirizzo | URL dell'istantanea JPEG o del flusso MJPEG, dal manuale della telecamera; `sim` = immagine simulata per le prove |
| Modo | *Istantanea JPEG* (una foto a ogni intervallo) oppure *Flusso MJPEG* (immagini continue) |
| Intervallo | ogni quanti secondi si prende un'immagine (anche 0,2 s) |
| Utente, password | se la telecamera li chiede (autenticazione Basic o Digest); per la password si può usare `${VARIABILE}` |
| Timeout | attesa massima di una risposta |
| Verifica il certificato HTTPS | da togliere per le telecamere con un certificato proprio |

**Prova** legge subito un'immagine con i dati scritti e la mostra, oppure dice cosa non va.
Indirizzi tipici dell'istantanea: Hikvision `http://IP/ISAPI/Streaming/channels/101/picture`,
Dahua `http://IP/cgi-bin/snapshot.cgi`, Axis `http://IP/axis-cgi/jpg/image.cgi`.

Un'istantanea alla risoluzione piena può pesare 300–800 kB: con più telecamere e intervallo di
1 secondo il traffico cresce in fretta, soprattutto nell'accesso remoto da rete mobile. Dove la
telecamera lo permette usa il flusso secondario a bassa risoluzione (Hikvision: canale `102`
invece di `101`) e un intervallo di 2–5 secondi per le pagine di sola sorveglianza.

Il pacchetto di installazione creato da questa configurazione non contiene le password delle
telecamere scritte in chiaro: vanno reinserite sul PC dell'impianto (restano quelle indicate come
`${VARIABILE}`).

::: nota
Conviene creare sulla telecamera un utente di sola visualizzazione da usare qui. Le telecamere
RTSP (video H.264) non sono ancora supportate: quasi tutte offrono anche l'istantanea JPEG.
:::

### Pagine protette da password

*Proprietà pagina › Protezione › Chiedi una password per aprire la pagina*. La password (almeno
4 caratteri; di sole cifre per usarla con il tastierino dei pannelli touch) vale anche
nell'accesso remoto. Lo sblocco resta valido per alcuni minuti dopo l'uscita dalla pagina
(predefinito 5; 0 = chiedi ogni volta). *Visualizza › Blocca pagine protette* (Ctrl+L) blocca
subito tutto, per esempio a fine turno. Dopo 5 tentativi errati si attende 60 secondi.

::: attenzione
Imposta anche **Impostazioni › Password della modalità modifica…**: senza, chiunque potrebbe
entrare in modifica e togliere la protezione alle pagine.
:::

## Log e storico

**Visualizza › Log e storico** (F9), o un *Pulsante log / storico* su una pagina, apre la
consultazione:

- **Log**: i file di log dei componenti, con filtro per livello e testo e aggiornamento
  automatico;
- **Storico**: i valori registrati nel database per tag e periodo, esportabili in CSV per Excel.

## Accesso remoto

L'accesso remoto mostra le pagine dell'HMI in un browser o in un'app sul telefono, in HTTPS. È
spento finché non lo si accende. Tutto si fa dalla finestra **Gestione remota** (menu Start, o
dall'HMI in modifica: *Modifica › Gestione remota*):

1. scheda **Utenti**: *Nuovo utente*, poi l'utente inquadra il codice QR con un'app di
    autenticazione (Google o Microsoft Authenticator, FreeOTP, Aegis);
2. scheda **Servizio**: *Avvia servizio*;
3. comunica agli utenti l'indirizzo, per esempio `https://192.168.1.10:8443`.

Ci sono due ruoli: il **visualizzatore** vede pagine, valori, trend e allarmi; l'**operatore**
può anche dare comandi, con le stesse conferme dell'HMI. Ogni accesso e ogni comando è
registrato in `logs\remote_audit.log`. Le istruzioni complete per utenti e amministratore sono in
`MANUALE_ACCESSO_REMOTO.txt`.

## Simulazione (DEMO)

Senza licenza, o con `scada start --demo`, i valori sono simulati. Nella sezione `mock` di
`plant.yaml` si sceglie come si comporta ogni tag:

| Tipo | Parametri | Comportamento |
|---|---|---|
| `sine` | `min`, `max`, `period_s` | sinusoide |
| `ramp` | `min`, `max`, `period_s` | dente di sega |
| `random` | `min`, `max`, `step` | variazione casuale limitata |
| `toggle` | `period_s` | Bool che commuta |
| `counter` | `step`, `period_s` | contatore |
| `follow` | `source`, `tau_s` | segue un altro tag (es. la velocità segue il setpoint) |
| `static` | `value` | valore fisso |

I tag non configurati ricevono una simulazione predefinita secondo il tipo; quelli scrivibili
mantengono l'ultimo valore scritto. Le connessioni NMEA 0183 e NMEA 2000 usano invece una
**simulazione di bordo** completa, con traffico AIS (capitolo [Driver](#simulazione-di-bordo)).
