# Strata GUI - un fork di Strata

[English](README-FORK.md) · **Italiano**

Questo repository è un fork di **[Strata](https://github.com/Niko1221/Strata)** di Niko1221 e dei contributori di
Strata, rilasciato con [licenza MIT](LICENSE). Il README originale resta invariato in [README.md](README.md) (con le sue
traduzioni); tutto ciò che fa il motore viene da quel progetto. Questa pagina descrive cosa aggiunge il fork -
**Strata GUI** - e come usarlo. Il nome è del fork; il motore (`strata.exe`), il codice del server, i nomi dei file
degli script e la cartella per utente `%APPDATA%\StrataPannello` tengono i loro.

Licenze:

- Strata e questo fork: MIT ([LICENSE](LICENSE)); l'avviso di copyright degli autori originali resta.
- Il codice di terze parti incluso tiene la sua licenza (`third_party/`, per esempio quella MIT di ggml) e l'avviso del
  font in `serve/web/fonts/OFL.txt` (SIL Open Font License 1.1).
- **I pesi dei modelli non fanno parte di questo repository** e hanno le loro licenze. Qwen3.8-Flash-Next è pubblicato
  da Qwen con i termini della sua scheda (Qwen Community License o Apache 2.0: controlla la scheda del modello esatto);
  fine-tune e quantizzazioni (OrcaRouter, Swift 1.5, Unsloth, ISTA-DASLab) possono aggiungere i propri termini. Il
  Loader mostra la licenza che ogni GGUF dichiara nell'intestazione (`general.license`), ma vale la scheda del modello.

## Indice

- [Come funziona Strata](#come-funziona-strata)
- [Cosa aggiunge questo fork](#cosa-aggiunge-questo-fork)
- [Requisiti e compilazione](#requisiti-e-compilazione)
- [Avvio: l'app, il browser, il server](#avvio-lapp-il-browser-il-server)
- [Usarlo come server (API OpenAI e Anthropic)](#usarlo-come-server-api-openai-e-anthropic)
- [Modelli: la cartella, lo stato, la scelta](#modelli-la-cartella-lo-stato-la-scelta)
- [Le impostazioni di caricamento, una per una](#le-impostazioni-di-caricamento-una-per-una)
- [Le impostazioni della chat (inferenza), una per una](#le-impostazioni-della-chat-inferenza-una-per-una)
- [Valori sicuri, la configurazione guidata e Machine Default](#valori-sicuri-la-configurazione-guidata-e-machine-default)
- [Calibrazione](#calibrazione)
- [Lingua](#lingua)
- [Dove stanno le impostazioni](#dove-stanno-le-impostazioni)
- [Le novità di questo giro](#le-novità-di-questo-giro)

## Come funziona Strata

Strata esegue una famiglia di modelli, Qwen3.8-Flash-Next (architettura `qwen4exp`: 48 strati, 512 esperti per strato,
10 esperti per token, una tabella n-gram per strato), su un PC la cui scheda video è molto più piccola del modello.

- **Livelli degli esperti.** La parte densa del modello (attenzione, esperti condivisi, embedding, la testa) sta in
  VRAM. Gli esperti instradati (gran parte del modello) stanno in un'*arena* in RAM. La VRAM che resta diventa una
  *cache degli esperti*: ci si copiano quelli usati più spesso. Un esperto trovato in VRAM si calcola sulla GPU; uno
  mancante lo calcola un gruppo di worker della CPU sulla copia in RAM. La quota di esperti trovati in VRAM (hit rate)
  è la leva principale della velocità.
- **Decodifica speculativa MTP.** Un piccolo livello di bozza propone fino a `--spec` token; il modello verifica la
  finestra in un solo passaggio e tiene la parte accettata. `--spec-min-p` dice quanto deve essere sicura la bozza.
- **Lettura del prompt a blocchi.** I prompt lunghi si leggono a blocchi (`--prefill auto`: fino a 8.192 token, o le
  varianti 16K / 32K); blocchi più grandi leggono prima e intanto prendono in prestito slot di esperti.
- **La tabella n-gram (PLE).** Ogni token legge anche righe di una grande tabella (~27-29 GB) che resta nel GGUF sul
  disco; `--ple-ram` la mette tutta, o una cache di righe, in RAM.

## Cosa aggiunge questo fork

- **Strata GUI (StrataGUI.exe)**, l'interfaccia principale su Windows: l'app web in una sua finestra (WebView2),
  aperta sul Loader, con l'icona nell'area di notifica; gli script la aprono di norma.
- **Il Loader** (scheda *Carica modello*): ogni impostazione del motore con il piano di VRAM, RAM e commit e la
  velocità prevista prima di caricare, la calibrazione, il ricaricamento; i **profili di carico**; i **Valori sicuri**
  calcolati per il tuo PC e modello.
- **Quale scheda contiene cosa.** *Loader*: tutto ciò che si decide al caricamento del modello (il modello, contesto
  massimo, cache KV e il suo streaming, lettura del prompt, MTP con finestra e min-p, cache degli esperti, thread CPU,
  slot paralleli, **VRAM da lasciare libera**, RAM n-gram, porta, immagini e proiettore), i profili di carico e il
  **profilo predefinito** (★, Machine Default, Valori sicuri: i valori di caricamento predefiniti stanno lì), la
  configurazione guidata, la calibrazione e Carica. *Info > Impostazioni*: le preferenze dell'app: chiave API,
  tema, lingua, cartella dei modelli, **modello predefinito per il server**, quota di RAM e commit lasciata agli altri
  programmi, se proporre la configurazione guidata all'avvio, e una scheda *Parametri di caricamento* con cosa gira
  adesso (per esempio "256K · q4_0 · spec 4 · 6 GB di VRAM liberi"), il profilo che corrisponde e **Apri il Loader**.
  *Info > Opzioni del server e predefiniti per le API*: le chiavi della configurazione che non sono valori di
  caricamento (alias, scaricamento dopo inattività, caricamento pigro, silenzio del motore, monitor delle API, apertura
  del browser) e cosa fa il server per i client API che non lo dicono (campionamento, budget di ragionamento,
  fit_max_tokens, ragionamento Anthropic, posizione del livello). Campionamento e ragionamento della Chat stanno nel
  pannello delle impostazioni della Chat; il Monitor mostra soltanto.
- **La configurazione guidata e Machine Default**: legge il PC (anche quale scheda pilota i monitor), chiede cosa
  lasciare agli altri programmi, calcola ed eventualmente misura i valori e li salva come profilo di carico e preset
  della chat predefiniti.
- **La cartella dei modelli**: i GGUF con il loro stato, la preparazione di quelli compatibili, la scelta del modello.
- **Impostazioni della chat che partono dal campionamento del modello** (la sua intestazione GGUF), preset salvati sul
  PC, politiche del contesto (stop, finestra scorrevole, compattazione), output strutturato.
- **Gli script** `Avvia-Strata.ps1` / `Ferma-Strata.ps1` con le stesse opzioni di Basalt (`-gui` / `-browser` /
  `-server`), la domanda prima di sostituire un server acceso, i processi gestiti per file PID, proprietario della
  porta e percorso completo - mai per nome.
- **Inglese e italiano** nell'app, negli script, nella riga di comando, nella pagina web e nella configurazione guidata.
- La porta 7232 di norma; `--ple-ram` nel motore; protezioni per la compilazione su Windows (`_CL_`/`CL` azzerate); il
  supporto di OrcaRouter IQ3_XXS (docs/ORCA.md).

## Requisiti e compilazione

- Una scheda NVIDIA (CUDA) o AMD (HIP) da 12 GB o più, 64 GB di RAM o più per i modelli completi (vedi
  [docs/MODELS.md](docs/MODELS.md)), un SSD.
- Windows 10 o 11, oppure Linux. L'app web e il server girano su entrambi; gli script PowerShell e Strata GUI sono per
  Windows (gli script con PowerShell 7, `pwsh`).
- Python 3.10+ in `.venv` (creato dal setup), con `requirements.txt` e `gguf-py` di llama.cpp.
- Per Strata GUI: il .NET 8 Desktop Runtime e il Microsoft Edge WebView2 Runtime (in Windows 11; senza, l'app offre il
  browser). Per compilarla serve il .NET 8 SDK.
- Il motore, l'ambiente virtuale e un primo modello: `SETUP.bat` (Windows) o `./setup.sh` (Linux), come nel README
  originale. L'app: `pwsh -File desktop\build.ps1` scrive `desktop\dist\StrataGUI\StrataGUI.exe`.

## Avvio: l'app, il browser, il server

`Avvia-Strata.ps1` ha le stesse opzioni di `Avvia-Basalt.ps1`; ognuna vale con uno o due trattini, maiuscole o
minuscole come capita (`-gui`, `--gui`, `-GUI`), e anche nella forma `--nome=valore`:

| Opzione | Cosa fa |
|---|---|
| *(nessuna)* = `-gui` | Apre **Strata GUI** con `--config` / `--model` / `--port` / `--vram-libera`. L'app avvia il server web **senza il modello** e mostra il Loader. Il browser non si apre; l'indirizzo viene scritto e resta disponibile. Senza l'app compilata: dice come compilarla e ripiega su `-browser`. |
| `-browser` | Il server legato a questa finestra (chiuderla o Ctrl+C ferma server e motore), il modello caricato subito, la chat nel browser; nessuna app. |
| `-server` | Solo il server, staccato dalla finestra, senza app né browser; ritorna quando il modello è carico (anche quando un agente ne legge l'output). Si ferma con `Ferma-Strata.ps1`. |
| `-riusa` / `-riavvia` | Con `-server`: la risposta data in anticipo a "è acceso un server con altri parametri" (sotto). |
| `--config "<profilo>"` | Un profilo di carico per nome (altrimenti il predefinito). Un nome sconosciuto elenca i profili ed esce con 1. |
| `--model "<percorso o nome>"` | Il modello da servire. |
| `--port N` | La porta (1-65535), al posto di quella del profilo. |
| `--vram-libera GB` | La VRAM da lasciare libera, al posto di quella del profilo (stesso nome e unità di Basalt). |
| `--lang it\|en` | La lingua dei messaggi. |
| `-prova` | Solo i controlli; non avvia niente. |
| `-prepara` | Prepara qui un modello "da preparare", poi avvia. |
| `-TimeoutMinuti N` | Quanto aspettare il caricamento (10). |

```powershell
pwsh -File Avvia-Strata.ps1                                   # l'app, profilo e modello predefiniti
pwsh -File Avvia-Strata.ps1 -browser --model "C:\models\...\Model-00001-of-00002.gguf" --port 7300
pwsh -File Avvia-Strata.ps1 -server --config "Contesto corto" --vram-libera 4   # agenti
pwsh -File Avvia-Strata.ps1 -prova -server                    # solo i controlli
pwsh -File Ferma-Strata.ps1 --port 7300                       # scarica, ferma quel server e il suo motore (-prova: dice cosa)
```

Lo script controlla i file, la memoria (la quota scelta di RAM e di limite di commit resta libera, il file di paging
non conta mai) e la VRAM, avvia `python -m serve.server --engine strata --config <configurazione> --lazy` e carica il
modello con `POST /load`. I vecchi `-Sfondo` (ora `-server`) e `-SenzaBrowser` funzionano ancora, con un avviso.

**Quando un server Strata di questa cartella risponde già** (su qualunque porta):

- **`-gui`**: si apre l'app, che chiede *Collegati al server in esecuzione* o *Cambia modello* (ferma solo quel server,
  poi avvia il suo e il Loader sceglie il modello).
- **`-browser`**: il browser si apre sul server acceso.
- **`-server`**: i parametri di caricamento chiesti si risolvono come per un avvio nuovo - **senza `--config` vale il
  profilo predefinito di adesso** (Machine Default, o quello scelto a mano) - e si confrontano con quelli del server
  acceso: il modello e ogni campo del profilo (formato KV, contesto, prefill, spec, spec-min-p, esperti in VRAM, VRAM
  lasciata libera, tabella n-gram, worker, richieste in parallelo, cache delle conversazioni, immagini; non la porta).
  Per i *Valori sicuri*, calcolati dalla memoria libera adesso, non si confrontano i campi che quella memoria
  dimensiona mentre il server la occupa.
  - **Uguali**: lo script si collega ed esce con 0, come prima.
  - **Diversi**: una finestra elenca le differenze (*in uso -> chiesti*) e chiede **Riusa il server avviato** o
    **Riavvia con i nuovi parametri**. `-riusa` / `-riavvia` rispondono in anticipo. Senza desktop chiede la console;
    senza desktop e senza risposta, o **senza risposta entro 60 secondi, riusa il server** - non ferma mai un server
    senza una risposta. La decisione viene scritta. Il riavvio ferma solo quel server (come `Ferma-Strata.ps1 --port`)
    e ne avvia uno con i parametri chiesti sulla porta chiesta.

`Ferma-Strata.ps1` trova il server dal file PID o dal proprietario della porta e ferma solo quell'albero di processi;
accetta `-port` / `--port`, `-prova` e `--lang`.

Su Linux (o a mano): `python -m serve.loader_cli resolve --base strata-orca-iq3_xxs.json --model "<modello>"` scrive la
configurazione accanto a quella di base, poi `python -m serve.server --engine strata --config <quel file>`.
`python -m serve.loader_cli --help` elenca gli altri comandi (`models`, `models-dir`, `default-model`, `prepare`,
`profiles`, `running`, `compare`, `wizard`).

### L'app

**Strata GUI** (`StrataGUI.exe` in `desktop\dist\StrataGUI\`) avvia il server web senza il modello
(`Avvia-Strata.ps1 -perApp`, dentro un Job Object che chiude tutto con l'app) e apre l'app web sul **Loader**: la
cartella dei modelli (con il selettore nativo *Sfoglia…*), il modello, i profili, ogni impostazione, la VRAM da
lasciare libera, le previsioni, *Valori sicuri* / *Machine Default*, la configurazione guidata e *Carica*. L'app e il
browser mostrano le stesse pagine, quindi ogni impostazione c'è in entrambi. Salvare un altro modello riavvia il server
(legge il tokenizer del modello quando parte) e poi lo carica con i valori scelti. `--subito` carica subito e apre la
chat.

Chiudere la finestra lascia il server acceso nell'area di notifica (*Apri*, *Ricarica con altri parametri…*, *Avvia
solo server (per agenti)…*, *Spegni*). La vecchia finestra di avvio nativa compare solo quando il server web non
parte, con il motivo. Senza il runtime WebView2 l'app offre il browser. L'icona è una "S" bianca su verde con il
badge "GUI" da 32 px in su (`desktop\StrataApp\make_icon.py`); la favicon della pagina web è la stessa "S".

## Usarlo come server (API OpenAI e Anthropic)

Avvia un server (`-server` senza interfaccia, oppure tieni aperta l'app o il browser) e punta qualunque client a
`http://127.0.0.1:7232` (o la porta scelta). Lo raggiunge solo questo PC, a meno che la configurazione dica `"host":
"0.0.0.0"` - allora imposta una chiave API.

| API | Endpoint |
|---|---|
| OpenAI | `POST /v1/chat/completions`, `POST /v1/responses`, `GET /v1/models`, `GET /v1/models/{id}` |
| Anthropic | `POST /v1/messages`, `POST /v1/messages/count_tokens` |
| Server | `GET /health`, `GET /v1/status`, `GET /props` (con `model_defaults`, il campionamento consigliato dal modello), `POST /load`, `POST /unload` |

- **Nome del modello**: gira un modello alla volta; qualunque nome in `model` è accettato, tranne l'id di un altro
  modello che `GET /v1/models` elenca come non caricato (vedi *L'elenco dei modelli* sotto).
- **Chiave API**: nessuna di norma. Con `--api-key`, `STRATA_API_KEY` o `"api_key"` nella configurazione, ogni
  richiesta `/v1/*` vuole `Authorization: Bearer <chiave>` o `x-api-key: <chiave>` (gli SDK ne mandano una); la pagina
  web la chiede in *Info > Impostazioni*.
- **Streaming**: `"stream": true` (server-sent events) su entrambe le API.
- **Ragionamento**: `reasoning_effort` `none` / `low` / `medium` / `high` (OpenAI), `thinking` (Anthropic);
  `reasoning_budget_tokens` (o `reasoning: {"max_tokens": N}`, o `thinking.budget_tokens` di Anthropic) lo limita.
- **Limiti di token**: la risposta e il ragionamento hanno limiti separati. Quello della risposta è il campo di
  lunghezza dell'API (`max_tokens`, `max_completion_tokens`, `max_output_tokens`); quello del ragionamento è
  `reasoning_budget_tokens`; ciascuno è illimitato se assente, e il contesto limita i due insieme. Un client che manda
  solo i campi standard non ha bisogno d'altro. `"token_limits": "total"` (nella configurazione di avvio, o in una
  singola richiesta) ripristina la lettura consueta, in cui `max_tokens` conta anche il ragionamento.
- Se il modello è scaricato (`--lazy`, `--idle-unload`), la prima richiesta lo carica e aspetta.

**L'elenco dei modelli.** `GET /v1/models` elenca per primo il modello servito (il `model_name` della configurazione,
per esempio `orcarouter-qwen3.8-flash-next-uncensored-iq3_xxs`, con `"status": {"value": "loaded"}`, o `"unloaded"`
mentre si carica alla prima richiesta) e i suoi alias, poi ogni modello della cartella dei modelli che il Loader mostra
come **pronto** (pack e bozza MTP preparati; uno ancora da preparare, o che Strata non può eseguire, non è elencato),
ciascuno con `"status": {"value": "unloaded"}`. L'id di un modello così è il suo nome breve, quello che accettano il
Loader e `Avvia-Strata.ps1 --model` (con un breve hash in coda quando due file hanno lo stesso nome). Ogni voce ha
`created` (la data del file), `owned_by`, `display_name`, la lunghezza del contesto quando l'intestazione la dice
(`context_length`; per il modello servito `meta.n_ctx` è il contesto con cui gira, per un altro `meta.n_ctx_train` il
più lungo con cui è stato addestrato), `architecture.input_modalities` (`image` quando la sua cartella ha un proiettore
visivo) e, solo su un server in ascolto su 127.0.0.1, il `path` del file. La cartella si legge dalle intestazioni GGUF,
su un thread, al massimo ogni 30 secondi: né l'elenco né una richiesta di chat aspettano il disco; funziona anche con
`--lazy`. Una richiesta che nomina un modello che l'elenco dà come non caricato (per id, nome del file o percorso)
riceve un 404 che dice come caricarlo, invece della risposta del modello caricato: OpenAI
`{"error": {"code": "model_not_found", ...}}`, Anthropic `{"type": "error", "error": {"type": "not_found_error", ...}}`.
I nomi generici (`strata`, `default`, `x`, nessuno) sono serviti come prima.

```bash
# forma OpenAI
curl http://127.0.0.1:7232/v1/models
# {"object": "list", "data": [
#   {"id": "orcarouter-iq3_xxs", "object": "model", "created": 1791900000, "owned_by": "strata",
#    "display_name": "orcarouter-iq3_xxs", "status": {"value": "loaded"}, "meta": {"n_ctx": 262144},
#    "context_length": 262144, "architecture": {"input_modalities": ["text"], "output_modalities": ["text"]},
#    "path": "C:/models/OrcaRouter-IQ3_XXS-00001-of-00002.gguf"},
#   {"id": "qwen3.8-flash-next-iq4_nl", "object": "model", "created": 1791900000, "owned_by": "strata",
#    "display_name": "Qwen3.8-Flash-Next-IQ4_NL", "status": {"value": "unloaded"}, "context_length": 262144,
#    "meta": {"n_ctx_train": 262144}, "quant": "IQ4_NL", "path": "C:/models/Qwen3.8-Flash-Next-IQ4_NL.gguf", ...}]}

# forma Anthropic: con l'header anthropic-version (o x-api-key senza Authorization)
curl http://127.0.0.1:7232/v1/models -H "anthropic-version: 2023-06-01"
# {"data": [{"type": "model", "id": "orcarouter-iq3_xxs", "display_name": "orcarouter-iq3_xxs",
#            "created_at": "2026-10-13T15:20:00Z"},
#           {"type": "model", "id": "qwen3.8-flash-next-iq4_nl", "display_name": "Qwen3.8-Flash-Next-IQ4_NL",
#            "created_at": "2026-10-13T15:20:00Z"}],
#  "has_more": false, "first_id": "orcarouter-iq3_xxs", "last_id": "qwen3.8-flash-next-iq4_nl"}

# un modello, nelle due forme; altrimenti 404 model_not_found / not_found_error
curl http://127.0.0.1:7232/v1/models/qwen3.8-flash-next-iq4_nl
curl http://127.0.0.1:7232/v1/models/qwen3.8-flash-next-iq4_nl -H "anthropic-version: 2023-06-01"

# una chat che nomina il modello non caricato
curl http://127.0.0.1:7232/v1/chat/completions -H "Content-Type: application/json" \
  -d '{"model": "qwen3.8-flash-next-iq4_nl", "messages": [{"role": "user", "content": "Ciao"}]}'
# 404 {"error": {"message": "The model 'qwen3.8-flash-next-iq4_nl' (C:/models/...) is not loaded (this server is
#   serving 'orcarouter-iq3_xxs'). Load it in the web page's Loader (choose it in the model list, then Load; Strata
#   loads it when it starts again), or start Strata with it: .\Avvia-Strata.ps1 --model qwen3.8-flash-next-iq4_nl",
#   "type": "invalid_request_error", "param": "model", "code": "model_not_found"}}
```

TODO (possibile in futuro: caricare su richiesta): Strata non cambia modello da solo quando una richiesta ne nomina un
altro dell'elenco; dice solo come caricarlo. Caricare il modello chiesto alla richiesta resta per dopo.

```bash
curl http://127.0.0.1:7232/v1/chat/completions -H "Content-Type: application/json" -d '{
  "model": "strata", "messages": [{"role": "user", "content": "Ciao"}], "reasoning_effort": "none"}'

curl http://127.0.0.1:7232/v1/messages -H "Content-Type: application/json" -H "anthropic-version: 2023-06-01" -d '{
  "model": "strata", "max_tokens": 512, "messages": [{"role": "user", "content": "Ciao"}]}'

curl http://127.0.0.1:7232/v1/messages/count_tokens -H "Content-Type: application/json" -d '{
  "model": "strata", "messages": [{"role": "user", "content": "Quanti token sono?"}]}'
```

```python
from openai import OpenAI
client = OpenAI(base_url="http://127.0.0.1:7232/v1", api_key="none")   # o la tua chiave
r = client.chat.completions.create(model="strata", messages=[{"role": "user", "content": "Ciao"}])
print(r.choices[0].message.content)
for chunk in client.chat.completions.create(model="strata", stream=True,
                                            messages=[{"role": "user", "content": "Conta fino a cinque"}]):
    print(chunk.choices[0].delta.content or "", end="")
r = client.responses.create(model="strata", input="Ciao")               # l'API Responses
print(r.output_text)
```

```python
import anthropic
client = anthropic.Anthropic(base_url="http://127.0.0.1:7232", api_key="none")
m = client.messages.create(model="strata", max_tokens=512, messages=[{"role": "user", "content": "Ciao"}])
print(m.content[-1].text)
with client.messages.stream(model="strata", max_tokens=512, messages=[{"role": "user", "content": "Ciao"}]) as s:
    for text in s.text_stream:
        print(text, end="")
```

**Claude Code**: `ANTHROPIC_BASE_URL=http://127.0.0.1:7232` (PowerShell: `$env:ANTHROPIC_BASE_URL =
"http://127.0.0.1:7232"`), e `ANTHROPIC_API_KEY` uguale alla chiave del server se ne ha una, poi avvia `claude`.

## Modelli: la cartella, lo stato, la scelta

La prima volta il Loader chiede la **cartella dei modelli** - dove sono i tuoi GGUF (dopo si cambia in *Info
> Impostazioni*, dove c'è anche il modello predefinito per il server). Propone le cartelle che trova
(`~/.lmstudio/models` e `~/.cache/lm-studio/models` di LM Studio, la cache di Hugging Face, `HF_HOME` / `HF_HUB_CACHE`)
e controlla che esista e si possa leggere. La cartella si scansiona ricorsivamente; si leggono solo le intestazioni dei
GGUF (mai i pesi) e il risultato resta in cache. I modelli divisi in shard contano come uno. Ogni modello ha uno stato:

- **Pronto**: esiste il suo pack (`packs/<nome>` con il tokenizer) e un runtime MTP.
- **Da preparare**: architettura e geometria di Qwen3.8-Flash-Next e formati di esperti che i kernel GPU del motore
  supportano. **Prepara** esegue i passi documentati in sfondo con un log (`tools/iq_pack.py`, il runtime MTP); prima
  controlla lo spazio su disco e che sia in uso meno del 75% del limite di commit.
- **Non compatibile**, con il motivo (altra architettura o geometria, formati di esperti senza kernel GPU, shard
  mancanti, file troncato). I proiettori di immagini (`mmproj`) e le bozze MTP si abbinano al modello della cartella.

**Quale modello serve il server**: `--model` > il modello del profilo indicato con `--config` > il **modello
predefinito per il server** (*Info > Impostazioni > Modello predefinito per il server*) > quello della configurazione di
base > lo script si ferma e dice come sceglierne uno.

## Le impostazioni di caricamento, una per una

Ognuna è un campo del Loader e di un profilo di carico; il piano accanto dice quanto costa prima di caricare.

| Impostazione | Cos'è | Consiglio |
|---|---|---|
| **Modello** | Il GGUF (shard 1) servito. | Un altro modello riavvia il server (il tokenizer si legge all'avvio). |
| **Formato della cache KV** (`--kv`) | fp16 / int8 / k8v4 / q4_0: byte per token della cache dell'attenzione (24 / 12,9 / 9,8 / 6,9 KB). | **q4_0**: più esperti restano in VRAM; un po' meno preciso sui documenti molto lunghi. |
| **Contesto massimo** (`--max-context`) | I token che una conversazione può tenere, fino a 262.144 (il contesto addestrato). | Il più lungo che entra; ogni token costa memoria KV. |
| **Dove sta il KV** (`--kv-resident`) | 0 = tutto in VRAM; altrimenti tante celle in VRAM, il resto in streaming dalla RAM bloccata. | Tutto in VRAM, salvo VRAM scarsa e RAM abbondante. |
| **Lettura del prompt** (`--prefill`) | auto (blocchi fino a 8.192 token), auto:16384 / auto:32768, un blocco fisso, o spenta. | **auto**: blocchi più grandi leggono prima e intanto prendono in prestito slot di esperti. |
| **MTP** (`--mtp`) | Il livello di bozza che propone token verificati in un passaggio. | Acceso quando il modello ha un runtime MTP. |
| **Finestra di verifica** (`--spec`, 1-8) | Token proposti a ogni verifica. | **4** (il migliore misurato qui); la configurazione guidata può misurare 3, 4 e 6. |
| **Sicurezza della bozza** (`--spec-min-p`, 0-1) | Quanto deve essere sicura la bozza per allungare la finestra. | **0,5**. |
| **Esperti in VRAM** (`--expert-cache`) | auto (tutta la VRAM che resta), una dimensione fissa, o nessuno. | **auto**: la leva principale della velocità. |
| **VRAM da lasciare libera** (`--vram-reserve-mib`, `--vram-libera GB`) | Quello che il motore lascia a desktop, altri programmi e driver. | Meno: più esperti, più veloce; di più: più sicuro per gli altri programmi e meno commit di Windows. La configurazione guidata la propone da cosa pilota i monitor. |
| **Tabella n-gram in RAM** (`--ple-ram`) | off (letta dall'SSD), auto (quanto la RAM può dare), tutta, o una dimensione. | **auto** (lascia libero il 15% della RAM; con una quota più grande scelta nella configurazione guidata, una dimensione fissa che la rispetta). |
| **Worker del pool CPU** (`--pool-workers`) | Thread che calcolano gli esperti che mancano in VRAM; 0 = uno per core fisico meno quello del thread principale. | Su una CPU ibrida: i P-core meno uno più metà degli E-core (15 su un 14900K). |
| **Richieste in parallelo** | Richieste generate insieme; ogni slot vuole la sua cache KV. | 1 per un solo utente. |
| **Cache delle conversazioni** | RAM che tiene le conversazioni recenti per riprenderle in fretta. | 0, salvo più client che si alternano. |
| **Immagini** (`vision`, `mmproj`) | L'encoder delle immagini e il suo proiettore. | Serve `strata-vision.exe` compilato; parte con un riavvio. |
| **Porta** | Dove ascolta il server. | Vale dal prossimo avvio. |
| **RAM / commit da lasciare liberi** | La quota tenuta per gli altri programmi (impostazione per utente, 15% di norma, 10-50%). | Si sceglie nella configurazione guidata; il file di paging non cresce mai, qualunque sia la quota. |

## Le impostazioni della chat (inferenza), una per una

Il pannello della chat (l'ingranaggio accanto alla casella del messaggio). Partono dal campionamento consigliato dal
modello (`general.sampling.*` del suo GGUF; OrcaRouter IQ3_XXS: temperatura 1,0, top-p 0,95, top-k 20); solo se il
modello non dichiara niente, quelli della scheda del modello (ragionamento 1,0 / 0,95 / 20; il pannello lo dice), e allora
la pagina non manda alcun campionamento: il server sceglie il set della scheda per lo stato di ragionamento della
richiesta (senza ragionamento: 0,7 / 0,8 / 20 con penalità di presenza). *Predefiniti del modello* torna a questi.

| Impostazione | Cosa fa | Consiglio |
|---|---|---|
| **Ragionamento** | `reasoning_effort` none / low / medium / high. | high per le domande difficili; none per risposte rapide. |
| **Token massimi di ragionamento** (`reasoning_budget_tokens`) | I token massimi del ragionamento (vuoto o 0 = nessun limite). | Limita i ragionamenti lunghi. |
| **Temperatura** | Casualità; 0 = sempre la parola più probabile (ripetibile). | Il valore del modello; più bassa per compiti esatti. |
| **Top-p / Top-k / Min-p** | Quali parole candidate si tengono (massa di probabilità / numero fino a 64 / soglia relativa). | I valori del modello. |
| **Penalità di ripetizione / presenza / frequenza** | Allontanano dal ripetere parole. | 1,0 / 0 / 0 (spente) salvo il modello vada in loop. |
| **Seed** | Un seed fisso ripete la stessa risposta. | Vuoto = casuale. |
| **Stringhe di stop** | Fino a 4, una per riga. | |
| **Token massimi della risposta** (`max_tokens`) | La risposta più lunga, ragionamento escluso (vuoto = fino alla fine). | |
| **Prompt di sistema** | Istruzioni lette prima della conversazione. | |
| **Formato della risposta** | Testo, oggetto JSON o schema JSON: la risposta si valida e si rigenera se non passa (fino a 2 volte, `structured_retries`); il ritentativo riceve l'errore e il punto in cui la risposta si è rotta, mai il testo scartato, e il ragionamento scorre mentre la risposta resta trattenuta fino al controllo. | |
| **Quando il contesto è pieno** | *Ferma al limite*, *Finestra scorrevole* (toglie i turni più vecchi, tiene prompt di sistema, primo messaggio e turni recenti), *Compatta* (alla soglia il modello riassume una volta la parte centrale). | Finestra scorrevole per le chat, Compatta per i lavori lunghi. |
| **Compatta al / messaggi recenti tenuti / token per la risposta** | La soglia (50-95%), i turni tenuti integri (1-64), lo spazio per la risposta. | 80% / 4 / 4.096. |
| **Mostra il ragionamento**, **Strumenti MCP**, **Proiezione sperimentale della velocità** | Visualizzazione, gli strumenti dei server MCP, il vettore di controllo del motore. | |
| **Usa anche per le altre app** | Condivide questi valori con i client API che non impostano i propri (`POST /settings`). | |

I **preset** salvano un insieme di questi valori sul PC (condivisi da app e browser). **Quali impostazioni usa una
pagina**: ogni pagina (un browser, l'app) ricorda, nella sua memoria, se segue **il predefinito** (il preset *Machine
Default* quando c'è, altrimenti i valori del modello - seguito quando cambia), **un preset salvato** (torna al
predefinito se è stato eliminato) o **valori modificati qui**; il pannello dice quale. *Rendi predefinito* sceglie un
altro preset predefinito.

## Valori sicuri, la configurazione guidata e Machine Default

I **Valori sicuri** sono il profilo di carico incorporato, calcolato dal PC di adesso e dal modello scelto con i valori
misurati migliori sul PC dove è nato il Loader: KV a 4 bit tutto in VRAM; `--prefill auto`; MTP con finestra di 4
token e `--spec-min-p 0.5`; `--ple-ram auto`; `--expert-cache auto`; una riserva di VRAM in proporzione alla scheda
(circa 3/16, da 1 a 6 GiB); il contesto più lungo tra 262.144 / 131.072 / 65.536 / 32.768 / 16.384 / 8.192 token il
cui piano lascia libera la quota scelta di RAM e di limite di commit con almeno 1 GiB di esperti sulla GPU; il pool
della CPU ibrida. *Perché questi valori* spiega ognuno. Misurati su i9-14900K, RTX 5090 32 GB, 128 GB con OrcaRouter
IQ3_XXS (12/10/2026): 188 tok/s senza ragionamento, 128 tok/s su una risposta lunga con ragionamento, 98,2-98,4% degli
esperti trovati in VRAM, ~61% delle bozze accettate, 892 tok/s di lettura del prompt con blocchi da 512 token.

**La configurazione guidata** (*Configurazione guidata* nella scheda Carica del Loader; l'app la propone al primo
avvio finché non c'è un Machine Default; `python -m serve.loader_cli wizard` senza pagina) trova i valori per
**questo** PC, perché l'app gira su macchine molto diverse:

1. **Questo PC.** RAM, limite di commit e quanto è in uso, il file di paging (che non deve mai crescere), i core della
   CPU, la GPU (una scheda non Blackwell viene segnalata: le velocità misurate vengono da una RTX 5090) e **quale
   scheda pilota i monitor** - le uscite video di Windows (la scheda del monitor principale, le uscite collegate al
   desktop) e il flag display-active di NVML. Il rilevamento si mostra e va confermato: *il monitor principale*, *solo
   un monitor secondario* (anche spento, che NVML vede comunque) o *nessun monitor* sulla GPU di calcolo. Molti PC
   pilotano il monitor dalla grafica del processore (qui una Intel UHD 770), e allora la scheda grande non ha quasi
   bisogno di VRAM per lui.
2. **Cosa lasciare agli altri programmi.** La quota di RAM / commit (15% proposto, 10-50%; si cambia poi in
   *Info > Impostazioni*) e la VRAM da lasciare
   libera: **0,5 GiB, più ~1,5 GiB se la scheda pilota il monitor principale o ~0,4 GiB se pilota solo un monitor
   secondario**. Quello che gli altri programmi usano ora sulla scheda si mostra ma non si somma: gli esperti
   prendono solo la VRAM libera al momento del caricamento.
3. **Il modello** scelto nel Loader, con il campionamento consigliato dal suo GGUF.
4. **I valori calcolati**: i Valori sicuri con queste risposte, ognuno con il suo motivo, il piano e la velocità.
5. **Misura** (facoltativa, 5-10 minuti, solo sotto il 75% del limite di commit in uso e con il modello del server):
   carica i valori con una finestra di verifica di **3, 4 e 6 token** (il motore legge `--spec` solo all'avvio: un
   caricamento ciascuna), confronta la memoria rimasta davvero libera con la quota (un gradino di contesto in meno se
   è sotto, al massimo due volte), calibra ognuno, tiene **il più veloce secondo la decodifica misurata** (a parità la
   finestra più corta) e lo carica. La tabella mostra ogni candidato e il commit che il motore usa davvero accanto a
   quello del piano.
6. **Salva come Machine Default**: il profilo di carico e il preset della chat *Machine Default*, resi predefiniti.

*Ripristina Machine Default* sta nel Loader accanto a *Ripristina valori sicuri* e nel pannello della chat accanto a
*Predefiniti del modello*. I Valori sicuri restano come ripiego calcolato.

**Quale profilo di carico è il predefinito** (gli script senza `--config`, l'app): quello scelto a mano con *Rendi
predefinito* finché esiste, altrimenti Machine Default quando la configurazione guidata l'ha salvato, altrimenti i
Valori sicuri; il salvataggio della configurazione guidata rende predefinito Machine Default.

```powershell
.venv\Scripts\python.exe -m serve.loader_cli wizard --dry                       # cosa salverebbe
.venv\Scripts\python.exe -m serve.loader_cli wizard --display none --free-share 15 --vram-libera 1
```

Opzioni di `wizard`: `--display auto|primary|secondary|none`, `--free-share` (15 o 0.15), `--vram-libera GB`,
`--model`, `--port`, `--dry`, `--force` (salva anche se adesso non entra), `--lang`. Esce con 0 salvato, 2 non entra
(niente salvato), 3 valori non validi o nessun modello.

## Calibrazione

*Calibra* (Loader, con il modello caricato; anche dopo il primo caricamento di un modello e nella misura della
configurazione guidata) manda tre richieste attraverso l'API del server: una risposta di 512 token senza
ragionamento, una con ragionamento e un prompt di ~8K token. Registra la velocità di decodifica con e senza
ragionamento, quella di lettura del prompt, la quota di esperti trovati in VRAM e l'accettazione delle bozze, per
modello e per impostazioni (un'impronta), in `calibration.json`. La previsione di velocità del Loader parte da lì:
*calibrata* quando le impostazioni sono quelle misurate, *stima* da un'altra calibrazione del modello, *stima grezza*
dalle misure di partenza. Il piano tiene anche il consumo del motore misurato con il modello caricato, così i piani
fatti dopo a modello scaricato corrispondono al commit reale.

## Lingua

Inglese o italiano ovunque - l'app, gli script, `loader_cli`, la pagina web e la configurazione guidata: `--lang it|en`
(script, app, `loader_cli`) o `STRATA_LANG`, altrimenti l'impostazione per utente scelta in *Info > Impostazioni >
Lingua* (condivisa da app, script e ogni pagina), altrimenti **inglese**. La lingua del sistema non si usa mai.

## Dove stanno le impostazioni

Per utente, in `%APPDATA%\StrataPannello` su Windows (`~/.local/share/strata` su Linux, `$XDG_DATA_HOME/strata`;
`~/Library/Application Support/Strata` su macOS; `STRATA_LOADER_DATA` la sostituisce):

- `profiles.json` - i profili di carico e il predefinito;
- `presets.json` - i preset della chat e il predefinito;
- `settings.json` - la cartella dei modelli, il modello predefinito per il server, la quota di RAM / commit, la lingua,
  cosa ha trovato la configurazione guidata, il consumo del motore misurato;
- `calibration.json`, `models.json`, `models-cache.json` - calibrazioni, modelli preparati, la cache della scansione;
- `app-state.json` - lo stato di Strata GUI (le versioni precedenti lo tenevano in `%LOCALAPPDATA%\Strata`; copiato
  una volta).

La cache WebView2 dell'app resta in `%LOCALAPPDATA%\Strata\WebView2`. I valori correnti della chat li tiene ogni pagina
nella sua memoria. Le configurazioni di esecuzione (`strata-*.json`) contengono percorsi del tuo PC e git le ignora.

**Prove su altri PC**: `STRATA_FAKE_SYSTEM`, `STRATA_FAKE_GPU`, `STRATA_FAKE_CPU`, `STRATA_FAKE_DISPLAYS` (JSON, letti
solo con `STRATA_FAKE_OK=1`; vedi `serve/hardware.py`) fanno leggere un altro PC al Loader, alla configurazione guidata
e agli script; `STRATA_ENGINE=mock` fa avviare agli script il motore finto.

## Le novità di questo giro

- **Strata GUI**: il nome mostrato, l'app `StrataGUI.exe` (prima StrataPannello.exe) e una nuova icona; motore,
  server e cartella dei dati tengono i loro nomi.
- **L'app è l'interfaccia principale**: gli script la aprono di norma; avvia il server senza modello e mostra il
  Loader web, quindi ogni impostazione del browser c'è anche nell'app; la vecchia finestra di avvio è solo un ripiego.
- **Opzioni unificate** (`-gui` / `-browser` / `-server`, `--config`, `--model`, `--port`, `--vram-libera`, `-prova`),
  le stesse di Basalt; `-server` non tiene più aperto il canale di un agente; la domanda prima di sostituire un server
  acceso, con `-riusa` / `-riavvia`.
- **Valori predefiniti veri**: la chat parte dal campionamento del modello; i valori di caricamento sono quelli misurati.
- **La configurazione guidata e Machine Default**, con il rilevamento dei monitor, la quota di RAM / commit come
  impostazione, una misura facoltativa e i pulsanti di ripristino.
- **Precedenza dei predefiniti**: profilo di carico scelto a mano > Machine Default > Valori sicuri; chat: per pagina,
  il predefinito (Machine Default > i valori del modello), un preset o valori modificati.
- **Dati**: tutto per utente in `%APPDATA%\StrataPannello`, anche lo stato dell'app.
- **Inglese e italiano** in tutto il progetto, inglese di norma.
