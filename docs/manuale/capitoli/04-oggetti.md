# Oggetti HMI

Gli oggetti si aggiungono dalla palette **Oggetti** in modalità modifica e si configurano con la
finestra **Proprietà** (doppio clic sull'oggetto). Le stesse pagine, con gli stessi oggetti, si
vedono anche nell'accesso remoto.

## Proprietà comuni

Tutti gli oggetti hanno queste proprietà, oltre a quelle del loro tipo:

| Proprietà | Significato |
|---|---|
| Id | identificativo univoco dell'oggetto, generato in automatico (`led_1`, `gauge_2`…) |
| Tag | tag di riferimento; l'elenco ha la ricerca e segnala i tag non adatti all'oggetto |
| Etichetta | testo mostrato sopra o dentro l'oggetto |
| X, Y, larghezza, altezza | posizione e dimensioni in pixel |
| Nascondi se / Disattiva se | tag Bool e valore che nasconde o disattiva l'oggetto in esercizio |

Nelle tabelle seguenti, *vuoto* indica che il valore viene calcolato (per esempio l'unità presa
dalla tabella tag).

**Valori non validi.** Un oggetto il cui tag non ha un valore valido (PLC scollegato, indirizzo
inesistente) diventa grigio con un punto esclamativo; il suggerimento che compare passandoci sopra
con il mouse ne spiega il motivo.

## Comandi

### Pulsante

![Pulsanti: commutazione (attivo, in verde), impulso, scrittura di un valore](img/pulsante.png)

Scrive su un tag scrivibile, di solito Bool. Il comportamento dipende dalla **Modalità**:

| Modalità | Effetto |
|---|---|
| `momentary` | il tag vale TRUE finché il pulsante è premuto (comando a uomo presente) |
| `toggle` | ogni pressione inverte il valore del tag (marcia/arresto) |
| `pulse` | TRUE, poi FALSE dopo *Durata impulso* (reset, avvio) |
| `set` | scrive sempre *Valore* (es. un numero di ricetta o un setpoint fisso) |

Con *Testo di conferma* compare una richiesta di conferma prima del comando. Il pulsante prende
il *Colore attivo* quando il tag è TRUE.

**Aree di click trasparenti.** Con *Trasparente (solo area di click)* il pulsante non ha né fondo
né bordo: si mette sopra un'immagine o un disegno (la pompa di un'immagine di sfondo, una zona
dell'impianto) e il clic sul disegno dà il comando. Il testo compare solo se è scritto
nell'*Etichetta*; quando il pulsante è attivo la zona si vela leggermente del *Colore attivo*, e
alla pressione si schiarisce. In modifica il riquadro tratteggiato lo mostra comunque. La stessa
opzione c'è sui pulsanti pagina, macro, ricetta e log / storico.

::: nota
Un'area trasparente copre ciò che le sta sotto: se si sovrappone a un inserimento numerico o a un
altro comando, il clic va all'oggetto più in alto. Si sistema con **Porta avanti / Porta
indietro** (menu Modifica o tasto destro), oppure ritagliando l'area con un poligono.
:::

{{proprieta:button}}

### Inserimento numerico

![Inserimento numerico, normale e con i pulsanti ▲▼](img/inserimento.png)

Mostra e modifica il valore di un tag numerico scrivibile. Il valore deve restare tra *Minimo* e
*Massimo* (vuoti = limiti del tipo di dato).

Con **Tastierino a schermo** (attivo di default) toccando il valore si apre un tastierino a tasti
grandi, pensato per i pannelli touch. Mostra il campo ammesso e non si chiude finché il valore non
è valido. Funziona anche con la tastiera fisica. Disattivandolo si scrive direttamente nel campo e
si conferma con Invio o ✓.

Con **Pulsanti ▲▼** ai lati del campo compaiono ▼ e ▲: ogni tocco scrive subito il valore attuale
± *Passo*, entro i limiti; tenendoli premuti si ripetono.

![Tastierino a schermo](img/tastierino.png){.piccolo}

{{proprieta:numeric_input}}

### Inserimento testo

![Inserimento testo, normale e con il testo nascosto](img/inserimento_testo.png)

Mostra e modifica il valore di un tag **String** scrivibile: codici lotto, nomi di ricetta, note
dell'operatore. *Lunghezza massima* limita i caratteri (0 = nessun limite); conviene indicarla
quando il tag nel PLC ha una lunghezza fissa (es. `HR200[20]` in Modbus, `D200[20]` in Omron).
A capo e tabulazioni non sono ammessi.

Con **Tastiera a schermo** (attiva di default) toccando il campo si apre una tastiera a tasti
grandi, pensata per i pannelli touch: lettere con le accentate italiane, cifre, maiuscole (⇧),
simboli (*?123*) e spazio. Si scrive in fondo al testo: ⌫ cancella l'ultimo carattere, *C* tutto
il testo. Funziona anche con la tastiera fisica. Disattivandola si scrive direttamente nel campo e
si conferma con Invio o ✓.

Con **Nascondi testo** il campo e la tastiera mostrano • al posto dei caratteri, per codici e
password.

![Tastiera a schermo](img/tastiera.png)

{{proprieta:text_input}}

### Slider e manopola

![Slider orizzontale e verticale, manopola](img/slider_manopola.png)

Lo **slider** è un potenziometro lineare, orizzontale o verticale; la **manopola** è un
potenziometro rotativo. Si collegano a un tag numerico scrivibile.

- Il trascinamento è **relativo**: il cursore si sposta di quanto si muove il dito e non salta
  dove si tocca, così un tocco involontario non cambia il valore.
- La manopola si gira attorno al centro; vicino al centro conta lo spostamento verticale.
- Durante il trascinamento il valore in anteprima è arancione. Si scrive **al rilascio** oppure,
  con *Scrittura* = `continuous`, anche durante il trascinamento (al massimo ogni 250 ms).
- *Chiedi conferma* chiede conferma prima di scrivere.
- Da tastiera: frecce = ± un passo, PagSu/PagGiù = ± 10 passi, Home/Fine = minimo/massimo.

{{proprieta:slider}}

La **manopola** ha le stesse proprietà, con *Angolo di rotazione* (da 90° a 340°, predefinito
270°) al posto di *Orientamento*.

### Pulsante pagina, pulsante macro, pulsante ricetta

![Pulsanti pagina (quello della pagina attiva in azzurro), pulsante macro, pulsante ricetta](img/pulsanti_navigazione.png){.largo}

**Pulsante pagina.** Apre la pagina scelta. Se il testo è vuoto mostra il titolo della pagina.
Sulla sua stessa pagina di destinazione prende il *Colore pagina attiva*: una barra di
navigazione copiata su ogni pagina indica così dove ci si trova.

{{proprieta:page_button}}

**Pulsante macro.** Esegue una macro del progetto, chiedendo la conferma impostata nella macro.
Mentre la macro è in corso prende il *Colore in esecuzione* e ignora altri clic. Un tag Bool
facoltativo lo colora quando vale TRUE (per esempio lo stato che la macro comanda).

{{proprieta:macro_button}}

**Pulsante ricetta.** Con l'azione *save* salva con un nome i valori attuali dei tag della
ricetta; con *load* fa scegliere una ricetta salvata, mostra il confronto con i valori attuali e
la scrive nei tag (capitolo [Configurazione](#ricette)).

{{proprieta:recipe_button}}

**Pulsante log / storico.** Apre la finestra *Log e storico* sulla scheda scelta. Con un tag e la
scheda storico mostra subito i dati registrati di quel tag. Nell'accesso remoto lo storico è
disponibile a tutti gli utenti, i file di log solo agli operatori.

{{proprieta:viewer_button}}

## Visualizzazione

### LED

![LED acceso e spento](img/led.png)

Mostra lo stato di un tag Bool con un colore per ON e uno per OFF. Con *Logica invertita* il LED
è acceso quando il tag è FALSE.

{{proprieta:led}}

### Visualizzatore numerico

![Visualizzatori numerici](img/visualizzatore.png)

Mostra il valore di un tag numerico con i decimali e l'unità scelti.

{{proprieta:numeric_display}}

### Barra

![Barre orizzontali e verticale](img/barra.png)

Barra di riempimento orizzontale o verticale, proporzionale al valore tra *Minimo* e *Massimo*.

{{proprieta:bar_gauge}}

### Gauge

![Gauge: lancetta e arco con fasce colorate e indicatori aggiuntivi; arco di riempimento; semicerchio](img/gauge.png){.largo}

Strumento analogico a lancetta, ad arco di riempimento o con entrambi.

- **Scala:** minimo e massimo, tacche numerate e di divisione, decimali della scala.
- **Forma:** ampiezza dell'arco (270° classico, 240° tachimetro, 180° semicerchio, 90°
  quadrante) e rotazione.
- **Fasce colorate:** intervalli scritti come `2400-2700 #f1c40f; 2700-3000 #e74c3c`.
- **Indicatori aggiuntivi:** setpoint, limiti consigliati… da un tag o con un valore fisso,
  ognuno con etichetta (in legenda, con il suo valore), colore e forma (triangolo sulla scala,
  lancetta sottile, tacca lunga, pallino).

Fuori scala la lancetta si ferma all'estremo.

{{proprieta:gauge}}

### Multistato

![Multistato: tre stati programmati e lo stato «tutti gli altri valori»](img/multistato.png){.largo}

Mostra un tag numerico (o Bool) come uno degli stati programmati. Per ogni stato si impostano
valore, testo, colore di fondo, del testo e del bordo, immagine di fondo e lampeggio. Uno stato
può valere per *tutti gli altri valori* (es. `Stato {value}?`).

Nell'editor degli stati: *Aggiungi*; *Duplica* copia lo stato selezionato con il valore
successivo; *Copia su tutti* porta l'aspetto (o aspetto e testo) dello stato selezionato su tutti
gli altri, da ritoccare poi uno per uno.

{{proprieta:multistate}}

### Testo

![Testi: titolo, testo su più righe, testo con il valore di un tag](img/testo.png)

Testo su una o più righe, con carattere, stile, colori, sfondo, bordo e allineamento. Se è
collegato a un tag, `{value}` e `{unit}` nel testo mostrano il valore e l'unità
(es. `Livello {value} {unit}`).

{{proprieta:text}}

### Data e ora

![Data e ora: data e ora, data estesa, ora grande](img/data_ora.png)

Mostra data e ora del PC dell'impianto, aggiornate ogni secondo, con lo stesso stile del
[Testo](#testo). Il *Formato* è un testo con i segnaposto:

| Segnaposto | Esempio | Segnaposto | Esempio |
|---|---|---|---|
| `{date}` | 21/12/2026 | `{time}` | 14:05:09 |
| `{hm}` | 14:05 | `{weekday}` | lunedì |
| `{day}` | 21 | `{month}` | 12 |
| `{month_name}` | dicembre | `{year}` | 2026 |
| `{hour}` | 14 | `{minute}` | 05 |
| `{second}` | 09 | `{week}` | 52 (settimana ISO) |

Per esempio `{weekday} {day} {month_name} {year}` mostra «lunedì 21 dicembre 2026», `Turno del
{date}` un testo con la data. Nell'accesso remoto l'oggetto mostra l'ora del PC dell'impianto
anche se il telefono o il PC remoto hanno l'orologio diverso.

{{proprieta:clock}}

### Immagine

![Immagine SVG usata come sinottico, con un testo sopra](img/immagine.png){.piccolo}

Mostra un'immagine SVG, PNG o JPG. Portata sullo sfondo fa da sinottico; sopra si possono mettere
testi, valori e comandi. Per un'immagine che fa da sfondo all'intera pagina conviene il tasto
destro › **Usa come sfondo della pagina**: l'immagine diventa lo sfondo nelle proprietà della
pagina (con lo stesso adattamento), sotto tutti gli oggetti, e non si può più selezionare per
sbaglio. I file scelti fuori dalla cartella del progetto possono essere copiati in
`config\images`, così il progetto resta trasferibile.

{{proprieta:image}}

Testo, immagine e multistato in esercizio non intercettano i clic: gli oggetti sottostanti restano
utilizzabili.

### Telecamera

![Telecamera (qui l'immagine simulata), con titolo e ora dell'immagine](img/telecamera.png){.piccolo}

Mostra le immagini di una telecamera IP: un'**istantanea JPEG** ricaricata a intervalli, oppure
un **flusso MJPEG**. Nella pagina si sceglie solo la telecamera; indirizzo, utente, password e
frequenza si impostano una volta per tutte in **Modifica › Telecamere…** (vedi
[Telecamere](#telecamere)). Le immagini arrivano solo mentre l'oggetto è visibile.

Se non arrivano immagini nuove, l'ultima resta velata con la scritta **Segnale assente** e il
motivo (telecamera non raggiungibile, password sbagliata…). In esercizio un clic apre la
telecamera ingrandita in una finestra. Nelle finestre pop-up la telecamera può essere un
parametro, per esempio `{telecamera}`: una sola pop-up serve tutte le telecamere.

{{proprieta:camera}}

Nell'accesso remoto le immagini passano dal server di scada-lite (al massimo due al secondo): il
browser non si collega mai alla telecamera e non ne conosce indirizzo e password.

### Trend

![Trend con due serie](img/trend.png){.largo}

Grafico di una o più serie (tag e colore) nel tempo. L'operatore sceglie l'intervallo (da 1 minuto
a 24 ore) dal menu del trend; il cursore mostra ora e valori sotto il mouse. Le linee si
interrompono quando la qualità non è GOOD; i tag Bool sono disegnati a gradino.

All'apertura il trend mostra i valori ricevuti dall'avvio dell'HMI e chiede al database i dati più
vecchi; sono disponibili solo i tag registrati. Senza database il trend mostra «storico non
disponibile» e continua in tempo reale. Se nell'intervallo non c'è nessun valore il grafico lo
scrive al centro. I tempi sono quelli del PC dell'impianto, anche nell'accesso remoto: un telefono
con l'ora diversa vede comunque i punti al posto giusto.

{{proprieta:trend}}

## Forme grafiche e animazioni

![Forme: rettangolo con riempimento animato, cerchio, poligoni, linea con freccia, rettangolo tratteggiato](img/forme.png){.largo}

*Rettangolo*, *Ellisse / cerchio*, *Poligono* e *Linea* servono a disegnare sinottici dinamici.
Hanno riempimento, colore e spessore del bordo, tratto (continuo, tratteggiato, punteggiato) e
opacità; la linea anche le frecce. Ridimensionando l'oggetto la forma si adatta.

**La linea si disegna**: scelta dalla palette (o da *Aggiungi qui*) il puntatore diventa una
croce; si fa clic sul punto iniziale e si trascina fino al finale, oppure si fanno due clic.
Durante il disegno si vedono lunghezza e angolo; i punti si agganciano alla griglia (con **Ctrl**
no), con **Maiusc** la linea resta orizzontale, verticale o a 45°, **Esc** o il tasto destro
annullano. Trascinando la linea dalla palette, il punto in cui la si lascia è quello iniziale.

**Vertici sulla pagina.** Selezionando una linea o un poligono compaiono i suoi vertici (cerchi
bianchi): si trascinano direttamente sulla pagina e il riquadro dell'oggetto si adatta da solo.
Nelle proprietà i vertici si modificano anche nell'editor della forma (doppio clic aggiunge un
vertice, tasto destro lo toglie), dove ci sono le forme pronte (triangolo, rombo, esagono, stella,
freccia, valvola…).

Nella scheda **Animazioni** ogni animazione si attiva e si collega a un tag:

| Animazione | Effetto |
|---|---|
| Colore | soglie di valore, ognuna con riempimento, bordo e lampeggio (per i Bool: 0 e 1) |
| Riempimento | riempie la forma in proporzione al valore, in una delle quattro direzioni |
| Posizione orizzontale / verticale | sposta l'oggetto di N pixel tra il valore minimo e il massimo |
| Larghezza / altezza | dimensione in percentuale di quella disegnata, con un bordo fermo a scelta |
| Rotazione | angolo da… a…, con centro di rotazione impostabile |
| Tocco | al clic esegue una macro o apre una pagina |

Le animazioni agiscono solo in esercizio. Con un tag senza valore valido l'animazione resta ferma
sul disegno; quella di colore diventa grigia. Senza *Tocco* le forme non intercettano i clic.

**Trasparenza e zone cliccabili.** Riempimento e bordo vuoti rendono la forma invisibile in
esercizio; il selettore dei colori ha anche il cursore *Alpha* per un colore semitrasparente
(per esempio una zona velata di rosso al 30% sopra un'immagine), mentre *Opacità* agisce su tutta
la forma. Con il *Tocco* il clic vale solo dentro la forma disegnata (per una linea, sul tratto),
anche se è trasparente: fuori dalla forma va all'oggetto sotto. Un poligono invisibile con il
tocco è quindi un'area di click della forma esatta di una parte dell'immagine di sfondo.

{{proprieta:rect}}

## Bersagli AIS

![Bersagli AIS: radar e elenco; in rosso la nave in rotta di collisione](img/ais.png){.largo}

Mostra il traffico navale ricevuto da un ricevitore o transponder AIS, su una connessione NMEA
0183 o NMEA 2000 (capitolo [Driver](#ais)).

**Collegamento.** Si crea un tag di tipo **String** con indirizzo `AIS.targets` sulla connessione
NMEA e lo si collega all'oggetto. Il tag non va registrato nello storico.

**Radar.** È centrato sulla nave propria, con i cerchi di distanza. In alto c'è il nord oppure la
prua (*Orientamento*). Ogni nave è una freccia orientata secondo la rotta, con un vettore lungo
quanto lo spazio che percorre in *Vettore di rotta* minuti; le navi ferme sono cerchi.

| Colore | Bersaglio |
|---|---|
| verde | nave di classe A (navi commerciali, passeggeri, pesca) |
| azzurro | imbarcazione di classe B (diporto) |
| giallo (rombo) | ausilio alla navigazione (boe, fari) e stazione a terra |
| **rosso** | **pericoloso**: CPA sotto *CPA di allarme* entro *TCPA di allarme* |

**Elenco.** Nome, distanza, rilevamento, velocità, CPA e TCPA; i bersagli pericolosi sono in cima,
poi gli altri per distanza.

**Dettagli.** Toccando un bersaglio, sul radar o nell'elenco, compaiono nome, MMSI, nominativo,
tipo, stato di navigazione, posizione, velocità, rotta, distanza, rilevamento, CPA, TCPA,
dimensioni e destinazione. Con **+** e **−** si cambia la portata, da 0,25 a 48 miglia.

::: nota
**CPA** (Closest Point of Approach) è la distanza minima a cui passerà il bersaglio se entrambe le
navi mantengono rotta e velocità; **TCPA** è il tempo che manca a quel momento. Un TCPA negativo
indica un bersaglio che si sta già allontanando.
:::

{{proprieta:ais_targets}}
