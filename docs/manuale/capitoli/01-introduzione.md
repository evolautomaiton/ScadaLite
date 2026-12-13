# Introduzione

scada-lite è un sistema SCADA per supervisionare e comandare impianti e macchine. Si collega ai PLC
e agli strumenti di campo, mostra i dati su pagine grafiche (HMI), registra lo storico su un
database e permette di consultare l'impianto da remoto, con un browser o con il telefono.

## Componenti

scada-lite è formato da quattro programmi indipendenti, che si avviano insieme con il comando
`scada start` o con le icone del menu Start.

| Componente | Che cosa fa |
|---|---|
| **HMI** | Interfaccia operatore: pagine grafiche con valori, comandi, trend e allarmi. Contiene anche l'editor delle pagine, dei tag e delle connessioni. |
| **Daemon** | Acquisizione: si collega ai PLC e agli strumenti, legge i tag e li passa al logger. Gira in background, anche senza HMI. |
| **Logger** | Registra i valori dei tag nel database MariaDB (tabella `tag_log`), per i trend storici e la consultazione. |
| **Accesso remoto** | Servizio HTTPS che mostra le stesse pagine dell'HMI in un browser o in un'app sul telefono, con utenti, password e codice di verifica. |

HMI, daemon e accesso remoto si collegano ognuno direttamente ai PLC: se uno si ferma, gli altri
continuano a funzionare.

![Schema dei componenti](img/schema_componenti.svg){.largo}

## Concetti principali

**Connessione.** Un collegamento a un PLC o a una rete di strumenti, con il suo driver (OPC UA,
Modbus, CAN…) e le sue impostazioni (indirizzo IP, porta seriale, velocità…). Un impianto può
avere più connessioni; un PLC spento non ferma le altre.

**Tag.** Una variabile dell'impianto: un ingresso, un'uscita, una misura, un setpoint. Ogni tag
ha un nome (es. `Tank_Level`), una connessione, un indirizzo nel PLC, un tipo di dato e, se
serve, le regole di registrazione e di allarme. I tag sono elencati nella **tabella tag**.

**Qualità.** Ogni valore ha una qualità: GOOD (valido) oppure BAD (PLC scollegato, indirizzo
inesistente, dato non ricevuto…). Gli oggetti con un valore non valido diventano grigi e mostrano
un punto esclamativo; passandoci sopra con il mouse se ne legge il motivo.

**Pagina e oggetti.** Il progetto HMI è formato da pagine; su ogni pagina si dispongono gli
**oggetti** (pulsanti, LED, visualizzatori, gauge, trend…), ognuno collegato a un tag.

**Esercizio e modifica.** In **esercizio** l'HMI mostra l'impianto e accetta i comandi. In
**modifica** (Ctrl+E) si disegnano le pagine; i comandi verso i PLC sono bloccati.

## Edizioni e licenza

Senza licenza scada-lite funziona in **DEMO**: tutte le funzioni, senza scadenza, ma i valori
sono **simulati** (nessuna comunicazione con i PLC) e niente viene registrato nel database. È
utile per provare il programma e per preparare il progetto in ufficio.

| | Demo | Sviluppo | Runtime |
|---|---|---|---|
| Esecuzione, allarmi, trend, log | sì | sì | sì |
| Modifica di pagine, tag, macro, ricette | sì | sì | no |
| Comunicazione con i PLC | **no, dati simulati** | sì | sì |
| Accesso remoto, storico, ricette | sì | secondo la licenza | secondo la licenza |
| Limite di tag e pagine | nessuno | facoltativo | facoltativo |
| Scadenza o monte ore | nessuno | facoltativo | facoltativo |

La licenza è legata al PC e si attiva senza Internet (capitolo [Installazione](#attivazione-della-licenza)).
Se il progetto supera i limiti di tag o pagine della licenza, la comunicazione con i PLC si
disattiva e l'HMI lo segnala in rosso.

## Requisiti

| | Requisito |
|---|---|
| Sistema operativo | Windows 10 o 11 a 64 bit; Linux con apt, dnf, zypper o pacman (Debian, Ubuntu, Fedora, openSUSE, Arch) |
| Python | 3.12, incluso nel pacchetto Windows; su Linux 3.11 o successivo, installato da `installa.sh` |
| Disco | circa 1 GB per il programma, più lo spazio per i log (meglio su un disco separato) |
| Schermo | le pagine si adattano alla finestra; per i pannelli operatore è previsto il tocco (tastierino a schermo) |
| Rete | Ethernet verso i PLC; porta seriale o adattatore USB per Modbus RTU e NMEA 0183; adattatore CAN per CAN, CANopen e NMEA 2000 |
| Database (facoltativo) | server MariaDB, anche su un altro PC |

Non servono diritti di amministratore per installare scada-lite su Windows.
