# Collegamenti hardware

Questo capitolo descrive come collegare fisicamente il PC ai PLC e agli strumenti, e come
configurare la connessione corrispondente in scada-lite.

::: attenzione
I collegamenti elettrici vanno eseguiti da personale qualificato, con l'impianto in sicurezza e
secondo le istruzioni del costruttore di ogni dispositivo. Usa sempre adattatori **isolati**
galvanicamente verso le linee seriali e i bus di campo: proteggono il PC dalle differenze di
potenziale dell'impianto.
:::

## Rete Ethernet

Riguarda i driver **OPC UA**, **Rockwell**, **Omron**, **Modbus TCP** e i gateway
seriale-Ethernet.

![Rete Ethernet dei PLC, separata dalla rete dell'ufficio](img/rete_ethernet.svg){.largo}

**Regole generali**

- Il PC e i PLC devono essere nella **stessa sottorete** (es. tutti `192.168.0.x` con maschera
  `255.255.255.0`), oppure raggiungibili attraverso un router configurato.
- Conviene una **scheda di rete dedicata** ai PLC, separata da quella dell'ufficio: il traffico
  dell'ufficio non disturba l'impianto e i PLC non sono esposti alla rete aziendale.
- Cavi di categoria 5e o superiore; negli armadi, switch industriali.
- Verifica: da *cmd* `ping 192.168.0.1` deve rispondere; poi *Prova connessione* nell'editor
  delle connessioni.

**Impostazioni del PC su Windows:** *Impostazioni › Rete e Internet › Ethernet › Modifica
impostazioni IP › Manuale*, IPv4: indirizzo (es. `192.168.0.10`) e maschera; lasciare vuoto il
gateway sulla scheda dei PLC.

### Siemens S7-1500 e S7-1200 (OPC UA)

| Dove | Che cosa |
|---|---|
| TIA Portal, proprietà CPU › OPC UA | attivare il server OPC UA; porta 4840 |
| TIA Portal, licenza runtime | licenza OPC UA adeguata alla CPU |
| Blocchi dati | variabili *Accessibili da HMI/OPC UA*, e *Scrivibili* per i comandi |
| scada-lite | driver `opcua`, *Endpoint* `opc.tcp://192.168.0.1:4840` |

### Rockwell / Allen-Bradley

| Dove | Che cosa |
|---|---|
| PLC | indirizzo IP del processore o del modulo EtherNet/IP (es. 1756-EN2T), impostato con BOOTP/DHCP Server o con il selettore del modulo |
| scada-lite | driver `rockwell`, *Indirizzo IP* del PLC o del modulo; per ControlLogix lo *Slot CPU* |

### Omron

| Dove | Che cosa |
|---|---|
| CX-Programmer / Sysmac Studio | indirizzo IP della CPU o della scheda Ethernet (es. CJ1W-ETN21), porta FINS 9600 |
| Nodo FINS | di solito l'ultimo numero dell'IP; il nodo del PC deve essere diverso |
| scada-lite | driver `omron`, protocollo `udp` (o `tcp` se abilitato nel PLC) |

### Modbus TCP

| Dove | Che cosa |
|---|---|
| Dispositivo | indirizzo IP, porta 502, eventuale *Unit ID* (dietro un gateway: indirizzo del dispositivo seriale) |
| scada-lite | driver `modbus_tcp`, *Indirizzo IP*, *Unit ID* |

## Linee seriali (Modbus RTU, NMEA 0183)

### Adattatori e porte

Si usa una porta seriale del PC o un adattatore USB-seriale (RS-485, RS-422 o RS-232).

- **Windows:** dopo aver installato il driver dell'adattatore (es. FTDI, CH340), la porta compare
  in *Gestione dispositivi › Porte (COM e LPT)* come `COM3`, `COM5`… Il numero si indica nel campo
  *Porta* della connessione. Lo stesso adattatore, collegato a un'altra presa USB, può cambiare
  numero.
- **Linux:** la porta è `/dev/ttyUSB0` (o `/dev/ttyACM0`). Il nome stabile, che non cambia
  ricollegando l'adattatore, è in `/dev/serial/by-id/`. L'utente deve far parte del gruppo
  `dialout` (lo fa `installa.sh`).

### RS-485 (Modbus RTU)

![Linea RS-485 con tre dispositivi](img/rs485.svg){.largo}

- **A catena**: la linea passa da un dispositivo all'altro; niente stelle e diramazioni lunghe.
- **Terminazione** da 120 Ω solo ai **due estremi** della linea (molti dispositivi e adattatori
  hanno un selettore o un ponticello per inserirla).
- **Polarizzazione**: la linea deve avere le resistenze di polarizzazione in un solo punto, di
  solito nell'adattatore o nel master; senza, la comunicazione può essere instabile.
- **Cavo**: doppino intrecciato schermato, con il comune (GND) collegato a tutti i dispositivi;
  lo schermo a terra da un solo lato.
- **Distanze**: fino a circa 1200 m a 9600 bit/s; al massimo 32 dispositivi per linea (di più con
  ricetrasmettitori a carico ridotto).
- **A e B**: i costruttori non usano tutti la stessa convenzione. Se non c'è comunicazione con
  tutto il resto corretto, **scambia A e B**.

Tutti i dispositivi della linea devono avere la stessa **velocità**, **parità** e **bit di stop**
(i dati sono sempre 8 bit), e ognuno un **Unit ID** diverso da 1 a 247. In scada-lite una
connessione `modbus_rtu` per linea: il dispositivo predefinito è l'*Unit ID* della connessione,
gli altri si indicano nell'indirizzo (`2:HR10`).

### RS-232

Collegamento punto-punto con un solo dispositivo, al massimo 15 m circa. Nei connettori DB9 il
segnale trasmesso da uno va nel ricevitore dell'altro:

| PC (DB9 maschio) | | Dispositivo |
|---|---|---|
| 2 RX | ← | TX |
| 3 TX | → | RX |
| 5 GND | — | GND |

### Gateway seriale-Ethernet

Un gateway porta una linea RS-485 sulla rete. Due modi di funzionamento:

| Modo del gateway | Driver scada-lite |
|---|---|
| *Modbus TCP → RTU* (il gateway converte il protocollo) | `modbus_tcp`, con l'*Unit ID* del dispositivo seriale |
| *TCP server trasparente* / *RTU su TCP* (il gateway inoltra i byte) | `modbus_rtu`, *Porta* = `tcp://192.168.0.60:4001` |

## Bus CAN (CAN, CANopen, J1939)

![Bus CAN con terminazioni ai due estremi](img/can_bus.svg){.largo}

- **Una sola linea** con una terminazione da 120 Ω a **ciascuno dei due estremi**. A bus spento,
  la resistenza tra CAN_H e CAN_L deve essere circa **60 Ω** (120 Ω: manca una terminazione;
  40 Ω: ce n'è una di troppo).
- **Derivazioni corte** verso i nodi (pochi decimetri ad alta velocità).
- Tutti i nodi alla **stessa velocità**. Lunghezza massima indicativa della linea:

| Velocità | 1 Mbit/s | 500 kbit/s | 250 kbit/s | 125 kbit/s | 50 kbit/s |
|---|---|---|---|---|---|
| Lunghezza | 25–40 m | 100 m | 250 m | 500 m | 1 km |

- CANopen: ogni nodo con un **numero di nodo** diverso (1–127). J1939: di solito 250 o 500 kbit/s
  e identificativi a 29 bit.

**Connettore DB9** (lo standard più diffuso negli adattatori CAN, CiA 303-1):

| Pin | Segnale |
|---|---|
| 2 | CAN_L |
| 7 | CAN_H |
| 3 | CAN_GND |
| 5 | schermo (facoltativo) |
| 9 | alimentazione esterna (facoltativa) |

### Adattatori CAN

| Adattatore | Driver da installare (Windows) | *Interfaccia* | *Canale* |
|---|---|---|---|
| PEAK PCAN-USB | PCAN-Basic (PEAK-System) | `pcan` | `PCAN_USBBUS1` |
| Kvaser | Kvaser CANlib | `kvaser` | `0` |
| IXXAT (HMS) | IXXAT VCI | `ixxat` | `0` |
| Vector | Vector XL Driver | `vector` | `0` |
| CANable, USBtin e simili (firmware slcan) | nessuno (porta COM) | `slcan` | `COM5` |
| CANable / candleLight (firmware gs_usb) | nessuno | `gs_usb` | `0` |
| Linux, qualunque adattatore supportato dal kernel | — | `socketcan` | `can0` |

**SocketCAN su Linux.** L'interfaccia va attivata con la velocità del bus. Il modo più comodo è
`./installa.sh --can can0:250000`, che la attiva all'avvio e quando si collega l'adattatore. A
mano: `sudo ip link set can0 up type can bitrate 250000`. Verifica del traffico: `candump can0`.

## NMEA 0183

![Collegamento NMEA 0183: diretto e con multiplexer](img/nmea0183.svg){.largo}

- Lo strumento che trasmette (*talker*: GPS, bussola, AIS) ha un'uscita differenziale RS-422,
  con due fili **TX+** (A) e **TX−** (B). Si collega all'ingresso **RX+** / **RX−** di un
  adattatore USB-RS422 o RS-485 **isolato** (optoisolato).
- Strumenti più vecchi (NMEA 0183 versione 1) hanno un'uscita a un filo più il comune: si collega
  l'uscita a RX+ e il comune a RX−.
- Un talker può alimentare più ascoltatori, ma **due talker non si collegano mai allo stesso
  ingresso**: per più strumenti serve un **multiplexer**, che riunisce le frasi su un'unica uscita
  USB, seriale, Ethernet o Wi-Fi.
- **Velocità:** 4800 bit/s per gli strumenti normali; 38400 bit/s per AIS e multiplexer
  (NMEA 0183-HS). Si imposta nel campo *Velocità* della connessione.

| Collegamento | *Porta* nella connessione |
|---|---|
| adattatore USB o porta seriale | `COM5` (Windows), `/dev/ttyUSB0` (Linux) |
| multiplexer o gateway in rete, TCP | `tcp://192.168.1.20:10110` |
| multiplexer o gateway in rete, UDP | `udp://:10110` (ascolto: serve la regola del firewall in entrata) |
| simulazione | `sim` |

Più programmi (HMI, acquisizione, accesso remoto) possono ascoltare la stessa porta UDP. Su una
porta seriale, invece, può leggere un solo programma alla volta: per HMI e acquisizione insieme
conviene un multiplexer di rete, o un programma che ridistribuisca le frasi in UDP.

## NMEA 2000

![Rete NMEA 2000](img/nmea2000.svg){.largo}

- Una **dorsale** con un **terminatore da 120 Ω a ciascuna estremità**, connettori a **T** per
  ogni dispositivo e **derivazioni** lunghe al massimo 6 m.
- La rete è alimentata a **12 V** in un solo punto, con fusibile (di solito a metà della
  dorsale).
- Dorsale fino a 100 m con cavo *Micro/Light*, fino a 200 m con cavo *Mid/Mini*; al massimo 50
  dispositivi.
- Velocità fissa: **250 kbit/s**.

**Connettore M12 a 5 poli (Micro-C):**

| Pin | Segnale | Colore del filo |
|---|---|---|
| 1 | schermo | nudo |
| 2 | NET-S (+12 V) | rosso |
| 3 | NET-C (0 V) | nero |
| 4 | NET-H (CAN_H) | bianco |
| 5 | NET-L (CAN_L) | blu |

### Interfacce verso il PC

| Dispositivo | *Interfaccia* | *Canale* |
|---|---|---|
| Yacht Devices YDWG-02 (Wi-Fi), server RAW | `ydraw` | `tcp://192.168.4.1:1457` (o `udp://:1456`) |
| Yacht Devices YDEN-02 (Ethernet), server RAW | `ydraw` | `tcp://<indirizzo del gateway>:1457` |
| Yacht Devices YDNU-02 (USB) | `ydraw` | `COM5` o `/dev/ttyACM0` |
| adattatore CAN-USB (PCAN, Kvaser…) con cavo M12 | `pcan`, `kvaser`… | come per il bus CAN; *Bitrate* 250000 |
| Linux con SocketCAN | `socketcan` | `can0`, attivato a 250000 bit/s |
| simulazione | `sim` | — |

Sui gateway Yacht Devices, nella pagina web di configurazione, si attiva un server in formato
**RAW** sulla porta indicata.

::: nota
scada-lite **ascolta soltanto**: non trasmette sul bus e non prende un indirizzo NMEA 2000. Può
essere collegato a una rete di bordo in funzione senza disturbarla.
:::

## Risoluzione dei problemi

| Sintomo | Causa probabile | Rimedio |
|---|---|---|
| Tutti i tag di una connessione BAD, *Prova connessione* fallisce | PLC spento, cavo, indirizzo IP o sottorete sbagliati, firewall | `ping` verso il PLC; controllare IP e maschera del PC |
| OPC UA: connessione rifiutata | server OPC UA non attivo, politica di sicurezza diversa, certificato non accettato | impostazioni OPC UA della CPU; *Sicurezza* della connessione |
| Trend vuoto o piatto, storico con orari sbagliati | orologio del PLC sfasato con *Ora dei campioni* `plc` | *Ora dei campioni* `pc` oppure orologio del PLC sincronizzato (NTP); il log del daemon indica lo sfasamento |
| Un solo tag BAD, gli altri buoni | indirizzo inesistente o tipo sbagliato | il suggerimento sull'oggetto indica il motivo; correggere l'indirizzo |
| Scrittura rifiutata | tag non *Scrivibile*, o protezione nel PLC | colonna *Scrivibile*; permessi di scrittura nel PLC |
| Modbus: nessuna risposta | velocità, parità, Unit ID, A/B invertiti, terminazione | confrontare i parametri; scambiare A e B |
| Modbus: valori assurdi nei `Real` | ordine dei byte | provare *Ordine byte* `CDAB` |
| Modbus: valori del registro accanto | indirizzo da 0 o da 1 | spostare l'indirizzo di uno |
| Porta seriale «occupata» | un altro programma la usa | chiudere l'altro programma (anche un'altra istanza di scada-lite) |
| CAN: nessun frame | velocità diversa, terminazioni, driver dell'adattatore | misurare 60 Ω tra CAN_H e CAN_L; verificare la velocità |
| NMEA 0183: nessuna frase | velocità (4800/38400), fili invertiti, porta | *Prova connessione*; scambiare + e − |
| NMEA 0183 via UDP: nessuna frase | firewall | regola in entrata per la porta UDP |
| AIS: distanza e CPA BAD | manca la posizione propria | il GPS deve essere sulla stessa connessione |
| DEMO: valori che cambiano da soli | nessuna licenza: dati simulati | attivare la licenza |
