# scada-lite — Manuale dell'accesso remoto

L'accesso remoto permette di vedere l'impianto da un browser o da un'app sul telefono, in modo sicuro.
Si possono vedere le pagine dell'HMI, i valori, i trend e gli allarmi. Gli utenti con il ruolo
«operatore» possono anche dare comandi.

Il manuale ha due parti:

- **Parte A**: per chi usa l'accesso remoto (operatori e visualizzatori).
- **Parte B**: per l'amministratore che installa il servizio e crea gli utenti.

---

## Parte A — Collegarsi da remoto

### Cosa serve

- Il **nome utente** e la **password**, ricevuti dall'amministratore.
- Un'**app di autenticazione** sul telefono, gratuita, per esempio:
  - Google Authenticator;
  - Microsoft Authenticator;
  - FreeOTP;
  - Aegis.
- L'**indirizzo** del servizio, per esempio `https://192.168.1.105:8443`.
- Il telefono o il PC devono essere **nella rete dell'impianto** oppure collegati con la **VPN**
  aziendale.

### 1. Registrare il codice nell'app (solo la prima volta)

1. Apri l'app di autenticazione e premi **«+»** oppure **«Aggiungi account»**.
2. Scegli **«Scansiona codice QR»** e inquadra il codice QR che ti mostra l'amministratore.
   Usa l'app, non la fotocamera del telefono.
3. Nell'app compare la voce **scada-lite (tuo nome)**, con un numero di 6 cifre che cambia ogni
   30 secondi.

Se il QR non si legge, scegli **«Inserisci chiave di configurazione»**:

- scrivi il codice segreto che ti dà l'amministratore (gruppi di 4 lettere e numeri);
- come tipo scegli **basato sul tempo**.

### 2. Accedere

1. Apri il browser all'indirizzo del servizio, per esempio `https://192.168.1.105:8443`.
2. **Solo la prima volta**, il browser può avvisare che il certificato non è attendibile:
   - succede perché il certificato è generato dall'impianto stesso;
   - scegli **Avanzate → Procedi** (oppure **Accetta il rischio e continua**);
   - se l'amministratore te l'ha data, confronta prima l'impronta del certificato.
3. Inserisci **utente**, **password** e il **codice a 6 cifre** che vedi in quel momento nell'app.
4. Premi **Entra**.

### 3. Installare l'app sul telefono (facoltativo)

Dopo l'accesso puoi aggiungere scada-lite alla schermata Home: si apre poi come un'app, a
schermo intero.

- **Android (Chrome):** menu **⋮** → **Installa app** (oppure **Aggiungi a schermata Home**).
- **iPhone (Safari):** pulsante **Condividi** → **Aggiungi alla schermata Home**.
- **PC (Chrome/Edge):** icona **Installa** nella barra degli indirizzi.

### 4. Usare la visualizzazione

- **Pagine:** si cambiano con i pulsanti di pagina dell'impianto oppure con il menu in alto a
  sinistra. La pagina si adatta allo schermo.
- **Allarmi:** il numero rosso in alto indica gli allarmi attivi, e lampeggia se ci sono allarmi
  da riconoscere. Toccalo per vedere l'elenco. Il riconoscimento si fa dall'HMI locale.
- **Pallino del collegamento** (accanto al nome utente):
  - verde: collegato;
  - rosso: collegamento interrotto; la pagina si ricollega da sola.
- **Comandi (solo operatori):** pulsanti, valori numerici (scrivi il valore e premi ✓,
  oppure usa ▼ ▲ se l'oggetto li ha: tenuti premuti si ripetono) e macro.
- **Ricette (solo operatori):** *Salva …* chiede il nome (si può sceglierne uno esistente per
  sovrascriverlo, con conferma); *Carica …* elenca i salvataggi, mostra in arancione i valori
  diversi da quelli attuali e, dopo la conferma, li scrive nei tag.
- **Log e storico:** il pulsante apre una pagina con due schede. *Storico* (tutti gli utenti):
  scegli tag e periodo, premi *Cerca*; *Esporta CSV* scarica i record per Excel. *Log* (solo
  operatori): scegli il file, il livello minimo e un testo da cercare; con *Aggiornamento
  automatico* le nuove righe compaiono ogni 5 secondi. Chiudi con × o con Esc.
  - Se un comando chiede conferma, compare una finestra «Conferma / Annulla».
  - Ogni comando viene registrato con il tuo nome.
- **Finestre pop-up:** si spostano trascinando la barra del titolo e si chiudono con **×**.
- **Pagine protette (🔒):** al posto della pagina compare la richiesta di password, con un
  tastierino. Lo sblocco vale solo per te. Lasciata la pagina, la password si richiede dopo
  qualche minuto (o subito, secondo l'impostazione della pagina). Il pulsante **🔒 Blocca** in
  alto riblocca tutte le pagine protette. Dopo 5 password errate si deve attendere un minuto.
- **Esci:** premi **Esci** in alto a destra quando hai finito.

### Problemi frequenti

| Problema | Cosa fare |
|---|---|
| La pagina non si apre | Controlla di essere nella rete dell'impianto o in VPN e che l'indirizzo inizi con `https://`. Se non basta, avvisa l'amministratore: il servizio potrebbe essere spento. |
| «Credenziali non valide» | Ricontrolla utente e password. Usa il codice **attuale** dell'app: se sta per scadere, aspetta il successivo. Ogni codice vale una sola volta. |
| Il codice è sempre rifiutato | L'ora del telefono deve essere **automatica** (Impostazioni → Data e ora → automatica). |
| «Troppi tentativi» | Dopo 5 errori l'accesso resta bloccato per 15 minuti. Aspetta, oppure chiedi all'amministratore. |
| «Sessione scaduta» | Dopo 15 minuti senza usare la pagina si esce in automatico. Rientra con un nuovo codice. |
| I pulsanti sono grigi | Il tuo utente è «visualizzatore» (solo lettura), oppure il comando è disattivato dall'impianto. |
| Ho cambiato telefono | Chiedi all'amministratore un nuovo codice QR. |

---

## Parte B — Amministratore: servizio e utenti

### La finestra «Gestione remota» (il modo più semplice)

Utenti, avvio e arresto del servizio e registro delle attività si gestiscono da una finestra.
Si apre in tre modi:

- **dall'HMI:** attiva la modalità modifica (Ctrl+E), poi menu **Modifica → Gestione remota…**;
- **da Windows:** menu **Start → SCADA → SCADA - Gestione remota**;
- **da terminale:** `./scada.sh remoto` su Linux, `scada remoto` su Windows, oppure
  `python -m web_remote gestione`.

La finestra ha tre schede.

**Servizio**

- Mostra lo stato del servizio: ● verde attivo, ● grigio fermo.
- **▶ Avvia servizio** e **■ Ferma servizio** lo accendono e lo spengono.
  - Il servizio gira in un processo a parte: resta attivo anche se chiudi la finestra o l'HMI.
  - Fermandolo, gli utenti collegati vengono scollegati.
- **Tag simulati** serve per provare senza PLC.
- **Accesso remoto abilitato** accende o spegne l'accesso remoto in `plant.yaml`
  (`remote.enabled`).
- L'elenco **Indirizzi** contiene gli indirizzi da comunicare agli utenti. Si copiano con
  **Copia indirizzo**; con **Apri nel browser** (o doppio clic) si prova subito il collegamento.
- In basso ci sono porta, reti ammesse, impostazioni di sicurezza e impronta del certificato.

**Utenti**

- **＋ Nuovo utente…**: nome, ruolo e password, scritta due volte. La finestra controlla i
  requisiti mentre scrivi.
  - Dopo **Crea utente** compare il **codice QR**, da far inquadrare subito all'utente con la
    sua app.
  - Sotto il QR c'è la chiave da inserire a mano, copiabile con **Copia chiave**.
  - Chiusa quella finestra, il QR non si vede più.
- Per l'utente selezionato:
  - **Nuova password…**;
  - **Nuovo codice QR…**, se ha cambiato o perso il telefono;
  - **Cambia ruolo**, da visualizzatore a operatore e viceversa (anche con doppio clic);
  - **Disattiva / Riattiva**;
  - **Elimina**.
- Le modifiche valgono subito, anche con il servizio acceso.

**Registro attività**

- Elenco degli ultimi accessi, comandi ed errori, dal più recente.
- Gli eventi non riusciti sono in rosso; **Solo eventi non riusciti** mostra solo quelli.
- In basso, le ultime righe del log del servizio: utili se il servizio non parte.

Le stesse operazioni si possono fare da terminale, come descritto nei paragrafi seguenti.

Da terminale, i comandi si danno in una **finestra del terminale**, aperta nella cartella di installazione.
Alcuni comandi chiedono la password, quindi non funzionano da finestre senza tastiera, come il
prompt `!` di Claude Code.

- **Linux:**
  ```
  cd /percorso/di/scada-lite
  .venv/bin/python -m web_remote ...
  ```
- **Windows** (finestra cmd nella cartella di installazione, per esempio `C:\SCADA`):
  ```
  .venv\Scripts\python -m web_remote ...
  ```

Negli esempi qui sotto è indicato solo `python -m web_remote …`.

### 1. Attivare il servizio (una volta)

Nel file `config/plant.yaml`, sezione `remote`:

```yaml
remote:
  enabled: true              # accende il servizio
  port: 8443
  allow: [127.0.0.0/8, 10.0.0.0/8, 172.16.0.0/12, 192.168.0.0/16]   # reti ammesse
  idle_minutes: 15           # uscita automatica per inattività
  lockout: {attempts: 5, minutes: 15}
```

Il servizio accetta collegamenti solo dalle reti in `allow`. Per impostazione predefinita sono le
reti private, VPN comprese.

> **Importante:** non aprire la porta 8443 verso Internet sul router. Da fuori si accede con la
> **VPN** dell'impianto.

### 2. Creare un utente

```
python -m web_remote utenti aggiungi mario --ruolo operatore
```

- `--ruolo operatore`: vede e comanda.
- `--ruolo visualizzatore`, che è anche il valore predefinito: vede soltanto.

Il programma:

1. chiede la **password** due volte. Deve avere almeno 12 caratteri e non contenere il nome
   utente. Mentre la scrivi non si vede nulla: è normale.
2. mostra un **codice QR**, da far inquadrare all'utente con la sua app di autenticazione. Sotto
   il QR c'è anche il segreto da inserire a mano.

Consegna all'utente nome, password e QR **di persona** o per canali separati. Non mandarli nello
stesso messaggio.

### 3. Gestire gli utenti

| Operazione | Comando |
|---|---|
| Elenco degli utenti | `python -m web_remote utenti elenco` |
| Nuova password | `python -m web_remote utenti password mario` |
| Nuovo codice QR (telefono cambiato o perso) | `python -m web_remote utenti totp mario` |
| Cambiare ruolo | `python -m web_remote utenti ruolo mario visualizzatore` |
| Sospendere un utente | `python -m web_remote utenti disattiva mario` |
| Riattivare un utente | `python -m web_remote utenti attiva mario` |
| Eliminare un utente | `python -m web_remote utenti rimuovi mario` |

Password, codice QR, ruolo e sospensione hanno effetto subito: le sessioni aperte di quell'utente
si chiudono entro pochi secondi.

Se un utente lascia l'azienda o perde il telefono, **disattivalo** o rigenera il suo QR.

Gli utenti sono salvati in `config/remote_users.yaml`:

- le password sono cifrate;
- il file è leggibile solo dal proprietario;
- **non va copiato né condiviso**.

### 4. Avviare e fermare il servizio

| Operazione | Comando |
|---|---|
| Avvio con i PLC configurati | `python -m web_remote` |
| Prova senza PLC (tag simulati) | `python -m web_remote --source mock` |
| Arresto | **Ctrl+C** nella finestra, oppure fermare il processo |

All'avvio il log mostra `Accesso remoto in ascolto su https://…:8443`.

Il servizio è indipendente dall'HMI: funziona anche se l'HMI locale è chiusa. Se il progetto
dell'HMI viene modificato e salvato, i browser collegati si aggiornano da soli.

Per la porta 8443 può servire una regola nel firewall del PC:

- **Linux:** `sudo ufw allow from 192.168.0.0/16 to any port 8443 proto tcp`
- **Windows:** Windows Defender Firewall → Regole connessioni in entrata → Nuova regola →
  Porta TCP 8443 → solo profilo «Dominio/Privato».

### 5. Certificato

Al primo avvio viene generato un certificato autofirmato in `config/remote_tls/`. Per vederne
l'impronta, da comunicare agli utenti per il controllo al primo accesso, e la scadenza:

```
python -m web_remote certificato
```

Per evitare l'avviso del browser si può usare un certificato rilasciato dalla CA aziendale,
indicando in `plant.yaml` i file del certificato e della chiave:

```yaml
remote:
  certificate: /percorso/certificato.pem
  private_key: /percorso/chiave.pem
```

### 6. Registro delle attività

Ogni accesso, accesso fallito, comando, comando rifiutato e uscita viene scritto in
`logs/remote_audit.log`. È un file di testo, una riga per evento, con data e ora, utente,
indirizzo IP e dettagli. Per esempio:

```
{"time": "2026-12-06T19:04:09+00:00", "event": "write", "user": "mario", "ip": "192.168.1.20", "tag": "Speed_Setpoint", "value": 2200.0}
```

Conviene controllarlo periodicamente, soprattutto per gli eventi `login_failed` e `lockout`.

### Riepilogo della sicurezza

- Collegamento cifrato HTTPS.
- Accesso solo dalle reti ammesse.
- Password e codice dell'app obbligatori per tutti.
- Blocco dopo troppi tentativi.
- Uscita automatica per inattività.
- Ruoli separati (vedere / comandare), con i comandi verificati dal server.
- Registro di tutte le attività.
- Pagine riservate protette da una password aggiuntiva, verificata dal server.
