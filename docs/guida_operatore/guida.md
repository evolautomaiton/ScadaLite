<div class="intestazione">
<div class="marchio">scada-lite</div>
<h1 class="titolo">Accesso remoto</h1>
<p class="sottotitolo">Guida per l'operatore · come collegarsi all'impianto dal telefono o dal computer</p>
</div>

<div class="dati" markdown="1">
**I tuoi dati di accesso** (li compila l'amministratore)

<table class="campi">
<tr><td>Indirizzo</td><td class="riga">https://</td></tr>
<tr><td>Utente</td><td class="riga"></td></tr>
</table>

La **password** te la comunica l'amministratore a voce o separatamente: non scriverla su questo foglio.
</div>

Per entrare servono **tre cose**: il tuo **utente**, la tua **password** e un **codice di 6 cifre**
che leggi sul telefono, in un'app apposita. Il codice cambia ogni 30 secondi: anche se qualcuno
scopre la tua password, senza il tuo telefono non può entrare.

I passi 1 e 2 si fanno **una sola volta**. Dopo, per collegarti, bastano i passi da 3 a 5.

## Installa l'app di autenticazione <span class="quando">una sola volta</span>

Sul telefono apri il **Play Store** (Android) o l'**App Store** (iPhone) e installa una di queste
app gratuite:

- **Google Authenticator**
- **Microsoft Authenticator**
- **FreeOTP**
- **Aegis** (solo Android)

Va bene quella che preferisci; se ne hai già una per altri servizi, usa quella.

## Registra il tuo codice <span class="quando">una sola volta, insieme all'amministratore</span>

<div class="affianca" markdown="1">
<div markdown="1">
L'amministratore crea il tuo utente e ti mostra sul suo schermo un **codice QR**.

1. Apri l'app di autenticazione e tocca **+** (oppure *Aggiungi account*).
2. Scegli **Scansiona codice QR** e inquadra il codice QR sullo schermo dell'amministratore.
   Usa l'app, **non** la fotocamera del telefono.
3. Nell'app compare la voce **scada-lite** con il tuo nome utente e un numero di 6 cifre.
</div>
<div markdown="1">
![Tocca + e poi «Scansiona codice QR»](img/app_aggiungi.svg){.telefono}
</div>
</div>

Se il QR non si legge, scegli **Inserisci chiave di configurazione** (o *Inserisci codice*): scrivi
la chiave che ti detta l'amministratore (gruppi di lettere e numeri) e, come tipo, scegli
**basato sul tempo**.

::: nota
Il codice QR si mostra solo in quel momento: non fotografarlo e non farlo inviare per e-mail o
chat. Se ti serve di nuovo (telefono nuovo, app cancellata), chiedi all'amministratore un nuovo QR.
:::

## Collegati alla rete dell'impianto

Il telefono o il computer devono essere collegati alla **rete dell'impianto**, oppure alla
**VPN aziendale** se sei fuori sede. Come collegarti alla VPN te lo spiega l'amministratore.

## Apri la pagina di accesso

Apri il browser (Chrome, Edge, Safari o Firefox) e scrivi l'**indirizzo** indicato in alto in
questa guida. Deve iniziare con `https://`.

::: attenzione
**Solo la prima volta** il browser può avvisare che *la connessione non è privata* o che *il
certificato non è attendibile*. Succede perché il certificato è creato dall'impianto stesso. Se
l'indirizzo è quello giusto, tocca **Avanzate** e poi **Procedi** (in Firefox: *Accetta il rischio e
continua*). Se l'avviso ricompare in seguito senza motivo, non procedere e avvisa l'amministratore.
:::

## Inserisci utente, password e codice

<div class="due" markdown="1">
<div markdown="1">
![La pagina di accesso](img/schermata_accesso.png)
</div>
<div markdown="1">
![Il codice di 6 cifre nell'app](img/app_codice.svg){.telefono}
</div>
</div>

1. **Utente**: il tuo nome utente.
2. **Password**: la tua password.
3. **Codice dell'app di autenticazione**: apri l'app e scrivi le **6 cifre** che vedi **in quel
   momento** sotto *scada-lite*. Se il cerchietto accanto al codice sta per finire, aspetta il
   codice successivo: hai tempo, il nuovo arriva in pochi secondi.
4. Tocca **Entra**.

Ogni codice vale **una volta sola**: per ogni accesso usa il codice nuovo.

## Aggiungi l'icona sul telefono <span class="quando">facoltativo</span>

Dopo il primo accesso puoi mettere scada-lite tra le app del telefono, così si apre a schermo
intero con un tocco:

- **Android (Chrome):** menu **⋮** → **Installa app** (o *Aggiungi a schermata Home*).
- **iPhone (Safari):** pulsante **Condividi** → **Aggiungi alla schermata Home**.
- **Computer (Chrome o Edge):** icona **Installa** nella barra dell'indirizzo.

## Quando hai finito

Tocca **Esci** in alto a destra. Se non usi la pagina per **15 minuti**, esci comunque in
automatico: per rientrare ti serve un codice nuovo dall'app.

Mentre sei collegato, il **pallino** accanto al tuo nome è **verde**; se diventa **rosso** il
collegamento si è interrotto e la pagina si ricollega da sola.

# Se qualcosa non va {.no-num}

| Cosa succede | Cosa fare |
|---|---|
| La pagina non si apre | Controlla di essere nella rete dell'impianto o in VPN e che l'indirizzo inizi con `https://`. Se ancora non va, avvisa l'amministratore. |
| «Credenziali non valide» | Ricontrolla utente e password (attenzione a maiuscole e minuscole). Usa il codice **attuale** dell'app, non uno già usato. |
| Il codice è sempre rifiutato | L'ora del telefono deve essere **automatica**: *Impostazioni → Data e ora → Imposta automaticamente*. |
| «Troppi tentativi» | Dopo 5 errori l'accesso si blocca per 15 minuti. Aspetta, oppure chiama l'amministratore. |
| «Sessione scaduta» | Sei uscito per inattività: rientra con un codice nuovo. |
| I pulsanti sono grigi | Il tuo utente può solo guardare, oppure il comando è disattivato dall'impianto. |
| Telefono nuovo, perso o app cancellata | Chiedi all'amministratore un nuovo codice QR. Se hai perso il telefono, avvisalo **subito**. |

::: attenzione
**Sicurezza**

- Non dire a nessuno la tua password e non scriverla sul telefono.
- Il codice di 6 cifre non va mai dettato o inviato ad altri, nemmeno a chi dice di essere
  dell'assistenza.
- Non usare l'utente di un collega: ogni comando dato da remoto viene registrato con il nome di
  chi l'ha dato.
- Se perdi il telefono o pensi che qualcuno conosca la tua password, avvisa subito
  l'amministratore.
:::
