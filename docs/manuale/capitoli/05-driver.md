# Driver

Un **driver** è il protocollo con cui scada-lite parla con un PLC o con una rete di strumenti. Ogni
connessione usa un driver; ogni tag appartiene a una connessione e ha un indirizzo scritto nella
forma di quel driver.

| Driver | Dispositivi | Collegamento |
|---|---|---|
| `opcua` | Siemens S7-1500 e S7-1200, qualunque server OPC UA | Ethernet |
| `rockwell` | Allen-Bradley ControlLogix, CompactLogix, Micro800, SLC 500, MicroLogix, PLC-5 | Ethernet (EtherNet/IP) |
| `omron` | Omron CJ, CS, CP, NJ/NX | Ethernet (FINS) |
| `modbus_tcp` | strumenti, inverter, PLC, gateway Modbus | Ethernet |
| `modbus_rtu` | strumenti, inverter, contatori su linea seriale | RS-485 / RS-232, o gateway seriale-Ethernet |
| `can` | centraline J1939, dispositivi con protocollo CAN proprietario | bus CAN |
| `canopen` | azionamenti, I/O remoti, encoder CANopen | bus CAN |
| `nmea0183` | GPS, bussole, ecoscandagli, anemometri, AIS, multiplexer | seriale, TCP o UDP |
| `nmea2000` | motori, serbatoi, batterie, strumenti di bordo, AIS | bus CAN nautico o gateway |
| `derived` | nessuno: tag calcolati con formule sugli altri tag | — |
| `mock` | nessuno: valori simulati | — |

I collegamenti fisici (cavi, terminazioni, adattatori) sono descritti nel capitolo
[Collegamenti hardware](#collegamenti-hardware).

## Funzionamento comune

- **Lettura.** I driver leggono solo i tag in uso, raggruppati per intervallo di *polling*, e
  comunicano all'HMI solo le variazioni. Le letture di indirizzi vicini sono unite in un'unica
  richiesta.
- **Scrittura.** Si possono scrivere solo i tag segnati come *Scrivibili*. Dopo una scrittura il
  tag viene riletto subito.
- **Errori.** Un indirizzo errato rende BAD solo quel tag. Se il PLC non risponde, tutti i tag
  della connessione diventano BAD e il driver ritenta la connessione a intervalli crescenti (1 s,
  2 s, 4 s… fino a 60 s); le altre connessioni continuano a funzionare.
- **Prova connessione.** Nell'editor delle connessioni verifica il collegamento e mostra le
  informazioni del dispositivo.

::: nota
Il controllo *Scrivibile* di scada-lite è un livello di sicurezza in più: non sostituisce le
protezioni di scrittura configurate nel PLC.
:::

## OPC UA (Siemens S7-1500 e altri)

OPC UA è il protocollo standard dei PLC moderni. Sugli S7-1500 e S7-1200 il server OPC UA è
integrato nella CPU.

{{impostazioni:opcua}}

**Indirizzi.** Il *node id* OPC UA della variabile, per esempio `ns=3;s="DB_HMI"."Motor_Start"`.
Il modo più semplice è usare **Sfoglia…** nell'editor dei tag, che mostra le variabili del PLC e
compila indirizzo, tipo e scrivibilità. Nei file CSV le virgolette si raddoppiano
(`"ns=3;s=""DB_HMI"".""Motor_Start"""`).

**Lettura.** I tag sono letti con le *subscription* OPC UA: il PLC invia i valori solo quando
cambiano, con l'intervallo di *Polling*.

**Ora dei campioni.** Con *Ora dei campioni* `pc` (predefinita) ogni valore porta l'ora in cui
arriva a questo PC; con `plc` porta l'ora del PLC (*SourceTimestamp*). Trend e storico confrontano
i campioni con l'orologio del PC: con `plc` e l'orologio del PLC non sincronizzato (data mai
impostata, ora legale, deriva) i punti finiscono fuori dal grafico e nel database con l'ora
sbagliata. Usare `plc` solo se il PLC è sincronizzato con NTP. In ogni caso il daemon misura lo
sfasamento dell'orologio del PLC e, se supera un minuto, lo scrive nel log.

**Configurazione dell'S7-1500 in TIA Portal:**

1. nelle proprietà della CPU: *OPC UA › Server › Attiva server OPC UA*;
2. nella licenza runtime della CPU, la licenza OPC UA adeguata;
3. nei blocchi dati, per ogni variabile: *Accessibile da HMI/OPC UA* e, per i tag da scrivere,
    *Scrivibile da HMI/OPC UA*;
4. verificare il namespace (di solito 3) con un client OPC UA, per esempio UaExpert.

Le scritture inviano il tipo esatto del tag (`Int` → Int16, `Real` → Float) e nessun timestamp,
come richiede l'S7-1500.

**Sicurezza.** Con una politica di sicurezza (`Basic256Sha256` o le `Aes…`) servono un
certificato client e la sua chiave, indicati nella sezione `opcua.security` di `plant.yaml`. Il
certificato va reso attendibile nella CPU e l'`application_uri` deve coincidere con l'URI del
certificato.

## Rockwell / Allen-Bradley (EtherNet/IP)

{{impostazioni:rockwell}}

| Famiglia | PLC | Indirizzo |
|---|---|---|
| `logix` | ControlLogix, CompactLogix, GuardLogix | nome del tag: `Motor_Start`, `Program:MainProgram.Speed`, `Recipe.Temp`, `Values[3]`, `Status.5` (bit di un DINT) |
| `micro800` | Micro820, 850, 870 | nome della variabile globale |
| `slc` | SLC 500, MicroLogix 1100/1400, PLC-5 | file dati: `N7:0`, `F8:2`, `B3:0/5`, `T4:0.ACC`, `ST9:0` |

All'apertura il driver legge dal PLC l'elenco dei tag; le letture di molti tag vanno in un'unica
richiesta. Per un ControlLogix si indica lo *Slot CPU*; per raggiungere un PLC attraverso altri
moduli si usa il *Percorso CIP* (es. `10.0.0.5/bp/2/enet/192.168.1.20/bp/0`).

## Omron (FINS)

Per i PLC CJ, CS, CP e NJ/NX. Sugli NJ/NX le variabili vanno mappate su aree di memoria
(es. `D`): l'accesso per nome di variabile non è supportato.

{{impostazioni:omron}}

| Indirizzo | Significato |
|---|---|
| `D100`, `D100.05` | parola / bit dell'area DM |
| `CIO10`, `10.01` | parola / bit CIO |
| `W20`, `H5`, `A200` | aree Work, Holding, Auxiliary (anche `.bit`) |
| `E0_100` | parola 100 del banco EM 0 (banchi da 0 a C) |
| `T5`, `C5` | valore attuale di timer e contatori |
| `D200[20]` | stringa di 20 caratteri da D200 |

Il numero di parole lette segue il tipo del tag: `Int` e `Word` 1, `DInt` e `Real` 2, `LReal` 4.
Nei valori su più parole la parola bassa è al primo indirizzo (*Ordine parole* `high_first` per
l'ordine opposto).

**Nodi FINS.** Lasciando vuoti *Nodo PLC* e *Nodo PC* si usa l'ultimo numero degli indirizzi IP
(es. PLC 192.168.250.**1** → nodo 1). Il nodo del PC deve essere diverso da quello del PLC.

## Modbus TCP e Modbus RTU

Modbus è il protocollo più diffuso per strumenti, inverter, contatori di energia e PLC di altre
marche. **Modbus TCP** passa su Ethernet; **Modbus RTU** su una linea seriale RS-485 o RS-232, o
attraverso un gateway seriale-Ethernet in modalità «RTU su TCP».

{{impostazioni:modbus_tcp}}

{{impostazioni:modbus_rtu}}

| Indirizzo | Significato | Funzioni |
|---|---|---|
| `HR100` oppure `40101` | holding register | lettura FC3; scrittura FC6, o FC16 su più registri |
| `IR5` oppure `30006` | input register (sola lettura) | FC4 |
| `CO10` oppure `00011` | coil | lettura FC1, scrittura FC5 |
| `DI3` oppure `10004` | discrete input (sola lettura) | FC2 |
| `HR10.3` | bit 3 di un registro | scrittura con lettura-modifica-scrittura |
| `HR200[20]` | stringa di 20 caratteri | |
| `2:HR10` | registro del dispositivo 2 invece di quello della connessione | |

::: attenzione
**Da 0 o da 1?** `HR100` è l'indirizzo di protocollo, che parte da 0. La notazione Modicon a 5 o 6
cifre parte da 1: `40001` = `HR0`, `40101` = `HR100`. Se i valori letti sono quelli del registro
accanto, il manuale del dispositivo usa l'altra convenzione.
:::

**Valori a 32 e 64 bit** (`DInt`, `Real`, `LReal`) occupano 2 o 4 registri; l'ordine dipende dal
dispositivo e si sceglie con *Ordine byte*:

| Ordine | Uso |
|---|---|
| `ABCD` | standard Modbus (parola alta per prima) |
| `CDAB` | parole scambiate: molto diffuso (molti PLC e strumenti) |
| `BADC`, `DCBA` | byte scambiati: raro |

Se un `Real` mostra valori assurdi (es. 1.4e-41 invece di 25.0) l'ordine è sbagliato.

**Lettura a blocchi.** I registri vicini sono letti insieme (al massimo 125 per richiesta, con
buchi fino a *Unione letture*). Se il dispositivo rifiuta un blocco che contiene indirizzi
inesistenti, i suoi tag vengono letti uno per uno.

**Più dispositivi sulla stessa linea RS-485.** Si crea una connessione con l'*Unit ID* più usato e
per gli altri dispositivi si scrive l'indirizzo con il prefisso (`2:HR10`, `3:HR10`). Su seriale
un dispositivo che non risponde rende BAD solo i suoi tag.

## CAN bus

Il driver `can` legge e scrive frame CAN grezzi: centraline J1939, dispositivi con protocollo
proprietario.

{{impostazioni:can}}

| Indirizzo | Significato |
|---|---|
| `0x181:0` | dal byte 0 del frame con ID 0x181 (lunghezza secondo il tipo del tag) |
| `0x181:2.3` | bit 3 del byte 2 |
| `0x18FF50E5:0` | frame con ID esteso a 29 bit (automatico sopra 0x7FF) |
| `0x300:0[8]` | stringa di 8 caratteri |

I tag si aggiornano appena arriva il frame. Con *Timeout ricezione* diventano BAD se il frame
smette di arrivare. Scrivere un tag invia il frame con quell'ID; con *Invio ciclico* i frame
scritti vengono ripetuti periodicamente (molti dispositivi lo richiedono).

## CANopen

{{impostazioni:canopen}}

| Indirizzo | Significato |
|---|---|
| `6041:00` | oggetto 0x6041 sottoindice 0 del nodo della connessione (SDO, letto a polling) |
| `5/6064:00` | stesso, sul nodo 5 |
| `6041:00.3` | bit 3 dell'oggetto |
| `1008:00[16]` | stringa (SDO segmentato) |
| `0x185:0`, `PDO:0x185:2.3` | dati di un PDO (sempre con `0x` o `PDO:`) |
| `HB`, `5/HB` | stato NMT dall'heartbeat (numero, o testo con un tag String); BAD dopo 3 s senza heartbeat |

Il tipo del tag deve corrispondere a quello dell'oggetto nel dizionario (es. `UInt` per un
UNSIGNED16). Con *Avvio NMT* il driver porta in *operational* il nodo o tutti i nodi; con *SYNC*
invia il messaggio di sincronismo se sulla rete non c'è già un master. La mappatura dei PDO si
configura con il programma del costruttore del dispositivo.

## NMEA 0183 e NMEA 2000

Due driver per la strumentazione nautica, **in sola lettura e solo ascolto**: gli strumenti
trasmettono da soli e i tag si aggiornano a ogni messaggio. Un dato che non arriva da più di
*Timeout ricezione* (5 s) rende il tag BAD. Scrivere un tag di queste connessioni dà errore.

La **Prova connessione** ascolta 2 secondi ed elenca frasi o PGN e dispositivi ricevuti: è il
modo più rapido per sapere che cosa trasmette la rete di bordo.

### NMEA 0183

Per GPS, bussole, ecoscandagli, anemometri, ricevitori AIS e multiplexer.

{{impostazioni:nmea0183}}

| Indirizzo | Significato |
|---|---|
| `RMC.lat`, `RMC.lon`, `RMC.sog`, `RMC.cog`, `RMC.valid` | campi con nome, da qualunque talker (GP, GN, II…) |
| `GPRMC.lat` | solo dal talker GP (con due GPS) |
| `GGA.altitude`, `HDT.heading`, `DPT.depth`, `MTW.temperature`, `VHW.stw` | altri campi |
| `MWV/R.speed`, `MWV/R.angle`, `MWV/T.speed` | vento apparente (R) o vero (T): il qualificatore è obbligatorio |
| `RPM/E1.rpm` | giri del motore 1 (E) o dell'asse (S) |
| `XDR/Barometer` | trasduttore XDR con quel nome (pressione, temperatura, tensione…) |
| `RMC:7`, `PGRME:1` | campo n. 7 della frase, anche di frasi proprietarie |

Frasi con campi con nome: RMC, GGA, GLL, VTG, HDG, HDT, HDM, THS, ROT, RSA, DPT, DBT, DBS, DBK,
MTW, MWV, MWD, VWR, VHW, VLW, XTE, RPM, XDR, MDA, ZDA. Se si scrive un campo sbagliato,
l'errore elenca quelli disponibili. Latitudine e longitudine sono in gradi decimali (Sud e Ovest
negativi); le altre grandezze nelle unità della frase (nodi, metri, °C). Se la frase dichiara dati
non validi (per esempio RMC con stato V, GGA con qualità 0) i suoi campi sono BAD.

### NMEA 2000

Bus CAN nautico a 250 kbit/s per motori, serbatoi, batterie e strumenti. Il driver non trasmette
nulla e non prende un indirizzo sul bus: non può disturbare la rete di bordo.

{{impostazioni:nmea2000}}

| Indirizzo | Significato |
|---|---|
| `127488.rpm` | giri del motore, istanza 0 |
| `127488[1].rpm`, `127489[1].oil_pressure` | motore 1 |
| `130306[2].speed`, `130306[2].angle` | vento apparente (`[3]` vero rispetto alla barca, `[0]` rispetto al nord): obbligatorio |
| `130312[instance=0,source=2].temperature` | filtro su più campi |
| `127488@23.rpm` | solo dal dispositivo con indirizzo 23 |
| `127501[0].s3` | 3° interruttore del banco 0 (tag Bool) |
| `65280:2`, `65280:2.3` | byte 2 (o bit 3 del byte 2) del messaggio |

| PGN | Contenuto | Campi |
|---|---|---|
| 127245 | timone | `position`, `angle_order` |
| 127250 | prua | `heading`, `deviation`, `variation` |
| 127251 / 127257 | accostata / assetto | `rate` [°/min] / `yaw`, `pitch`, `roll` |
| 127488 | motore, rapido | `rpm`, `boost` [bar], `tilt` |
| 127489 | motore, parametri | `oil_pressure` [bar], `oil_temp`, `temperature` [°C], `alternator` [V], `fuel_rate` [L/h], `hours`, `coolant_pressure`, `fuel_pressure`, `load`, `torque` [%] |
| 127493 | trasmissione | `gear` (0 avanti, 1 folle, 2 indietro), `oil_pressure`, `oil_temp` |
| 127501 | banco interruttori | `s1` … `s28` |
| 127505 | serbatoio | `level` [%], `capacity` [L], `type` |
| 127506 / 127508 | batteria | `soc`, `soh` [%], `time_remaining` [min] / `voltage`, `current`, `temperature` |
| 128259 / 128267 / 128275 | velocità / profondità / log | `stw`, `sog` / `depth`, `offset` [m] / `total`, `trip` [nm] |
| 129025 / 129026 / 129029 | posizione / COG e SOG / GNSS | `lat`, `lon` / `cog`, `sog` / `lat`, `lon`, `altitude`, `satellites`, `hdop`, `date`, `time` |
| 129283 / 129539 | fuori rotta / DOP | `xte` [m] / `hdop`, `vdop` |
| 130306 | vento | `speed`, `angle` |
| 130310 / 130311 | ambiente | `water_temp`, `air_temp`, `pressure` [hPa] / `temperature`, `humidity`, `pressure` |
| 130312 / 130313 / 130314 / 130316 | temperatura / umidità / pressione | `temperature` [°C], `humidity` [%], `pressure` [hPa] |
| 126992 | ora | `date`, `time` |

Unità: angoli in gradi, velocità in nodi (con il suffisso `_ms` in m/s, es. `128259.sog_ms`),
temperature in °C. I valori «non disponibile» trasmessi dallo strumento rendono il tag BAD. I
messaggi lunghi (fast-packet) sono ricomposti automaticamente; i PGN proprietari fast-packet non
noti si aggiungono in *PGN fast-packet aggiuntivi*.

### AIS

Con entrambi i driver scada-lite riceve i bersagli AIS: dalle frasi `!AIVDM` (e `!AIVDO`, la nave
propria) su NMEA 0183, oppure dai PGN 129038, 129039, 129041, 129794, 129809 e 129810 su NMEA
2000. Un bersaglio non ricevuto da più di *Validità AIS* minuti viene rimosso.

| Indirizzo | Significato |
|---|---|
| `AIS/247123456.sog` | campo del bersaglio con quell'MMSI |
| `AIS/NEAREST.name`, `AIS/NEAREST2.distance` | bersaglio più vicino, secondo più vicino… (fino a 50) |
| `AIS/CPA.cpa`, `AIS/CPA.tcpa`, `AIS/CPA.name` | bersaglio con il CPA minore tra quelli in avvicinamento entro *Orizzonte CPA*; `CPA2`… i successivi |
| `AIS/OWN.lat`, `AIS/OWN.sog` | nave propria |
| `AIS.count` | numero di bersagli |
| `AIS.targets` | elenco dei bersagli per l'oggetto *Bersagli AIS* (tag String) |

Campi: `mmsi`, `name`, `callsign`, `imo`, `class` (A, B, AtoN, base), `ship_type_text`,
`nav_status_text` (es. «all'ancora»), `lat`, `lon`, `sog` [nodi], `cog`, `heading`, `length`,
`beam`, `draught` [m], `destination`, `age` [s], e calcolati rispetto alla nave propria
`distance` [miglia], `bearing` [°], `cpa` [miglia], `tcpa` [min].

La posizione della nave propria viene dal GPS sulla stessa connessione: senza, distanza e CPA sono
BAD. **Allarme anticollisione:** un tag `AIS/CPA.cpa` con *Soglia bassa* = 0,5 nella tabella tag.

### Simulazione di bordo

Con *Porta* = `sim` (NMEA 0183) o *Interfaccia* = `sim` (NMEA 2000), e sempre in DEMO, i driver
ricevono messaggi veri generati da una scena simulata: funzionano tutti gli indirizzi. La nave
propria naviga a 6,5 nodi su un cerchio al largo di Genova, con GPS, bussola, vento, profondità,
temperature, due motori, serbatoi, batteria e traffico AIS. Ogni 25 minuti una nave arriva in
rotta di collisione, per provare gli allarmi su CPA e TCPA.

## Simulato

Il driver `mock` genera valori simulati per i suoi tag, come in DEMO (capitolo
[Configurazione](#simulazione-demo)). Serve per preparare pagine e prove prima di avere il PLC.

{{impostazioni:mock}}

## Tag calcolati

Il driver `derived` non comunica con alcun dispositivo: i suoi tag hanno come valore il risultato
di una **formula** sugli altri tag. Servono a correggere o convertire un valore letto dal PLC
prima di mostrarlo, registrarlo o usarlo per un allarme: scalature, cambi di unità, somme,
medie, stati ricavati da più segnali.

Si crea una connessione con driver *Tag calcolati* (es. `calcolati`); ogni tag di quella
connessione ha la formula al posto dell'indirizzo. Nell'editor il riquadro *Indirizzo nel PLC*
diventa *Calcolo* e il campo *Indirizzo* diventa *Formula*.

{{impostazioni:derived}}

| Esempio di formula | Risultato |
|---|---|
| `Tank_Raw * 0.1 + 2` | guadagno e offset |
| `(Temp_F - 32) / 1.8` | da gradi Fahrenheit a Celsius |
| `scale(Level_Raw, 0, 27648, 0, 100)` | scala lineare: grezzo 0…27648 → 0…100 % |
| `max(T1, T2, T3)`, `(T1 + T2) / 2` | calcoli su più tag |
| `Motor_Running and not Alarm_Active` | condizione (tag Bool) |
| `bit(Status_Word, 3)` | bit 3 di una parola |
| `"Blocco" if Fault else "In funzione" if Burner_On else "Pronta"` | testo di stato (tag String) |
| `tag("Linea1.Velocità") * 60` | tag con un nome che contiene punti o altri simboli |

- **Operatori.** `+ - * /`, `//` (divisione intera), `%` (resto), `**` (potenza), confronti
  (`== != < <= > >=`), `and`, `or`, `not`, `a if condizione else b`, operatori sui bit
  `& | ^ ~ << >>` (`^` è lo XOR, non la potenza). Il separatore decimale è il punto.
- **Funzioni.** `abs`, `min`, `max`, `round(x, cifre)`, `floor`, `ceil`, `trunc`, `sqrt`, `exp`,
  `log`, `log10`, funzioni trigonometriche (in radianti), `degrees`, `radians`, `hypot`, `int`,
  `float`, `bool`, `str`, `scale(x, in_min, in_max, out_min, out_max)`, `clamp(x, min, max)`,
  `bit(x, n)`, `if_(condizione, a, b)`; costanti `pi` ed `e`.
- **Tipo.** Il risultato è convertito nel tipo del tag: per i tipi interi è arrotondato, per i
  Bool vale vero se diverso da zero.
- **Aggiornamento.** Il tag si ricalcola a ogni variazione dei tag usati (il polling non serve).
  Una formula può usare anche altri tag calcolati, ma senza riferimenti circolari.
- **Qualità.** Se un tag usato è BAD, anche il tag calcolato è BAD e il motivo indica quale tag
  manca; un errore di calcolo (divisione per zero, radice di un numero negativo…) rende il tag BAD
  con la descrizione dell'errore. In DEMO i tag calcolati funzionano sui valori simulati.

**Scrittura.** Un tag calcolato si può scrivere dall'HMI se è segnato *Scrivibile* e ha una
**formula di scrittura** (colonna `write_formula`) nella forma `Tag_destinazione = espressione`,
dove `value` è il valore impostato dall'operatore. Il risultato viene scritto nel tag
destinazione, che deve essere scrivibile. Per esempio, un setpoint mostrato in °F e scritto nel
PLC in °C:

| Campo | Valore |
|---|---|
| Formula | `Boiler_Setpoint * 1.8 + 32` |
| Formula di scrittura | `Boiler_Setpoint = (value - 32) / 1.8` |

::: nota
La formula di scrittura deve essere l'inversa della formula di lettura: dopo la scrittura il tag
calcolato viene ricalcolato dal valore riletto, e se le due formule non corrispondono mostra un
valore diverso da quello impostato.
:::
