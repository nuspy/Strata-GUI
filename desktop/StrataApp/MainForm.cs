// Strata GUI's window: a short loading screen while the web server starts (without the model), then the web app in WebView2
// opened on its Loader; the notification-area icon keeps Strata running when the window is closed (Apri, Ricarica con
// altri parametri…, Avvia solo server…, Spegni).
using System.Diagnostics;
using System.Text.Json;
using Microsoft.Web.WebView2.Core;
using Microsoft.Web.WebView2.WinForms;

namespace StrataApp;

internal sealed class MainForm : Form
{
    private readonly Options opts;
    private readonly ServerHost host;
    private readonly EventWaitHandle showSignal;
    private readonly WebView2 web = new() { Dock = DockStyle.Fill, Visible = false };
    private readonly Panel loading = new() { Dock = DockStyle.Fill, BackColor = Color.FromArgb(249, 250, 251) };
    private readonly Label title = new() { AutoSize = false, Height = 44, Dock = DockStyle.Top, Font = new Font("Segoe UI", 18f, FontStyle.Bold), ForeColor = Color.FromArgb(34, 30, 31) };
    private readonly Label sub = new() { AutoSize = false, Height = 52, Dock = DockStyle.Top, Font = new Font("Segoe UI", 11f), ForeColor = Color.FromArgb(70, 70, 70) };
    private readonly ProgressBar bar = new() { Style = ProgressBarStyle.Marquee, Dock = DockStyle.Top, Height = 8, MarqueeAnimationSpeed = 25 };
    private readonly TextBox log = new() { Multiline = true, ReadOnly = true, ScrollBars = ScrollBars.Vertical, Dock = DockStyle.Fill, Font = new Font("Consolas", 9.5f), BorderStyle = BorderStyle.None, BackColor = Color.FromArgb(27, 31, 35), ForeColor = Color.FromArgb(230, 233, 236) };
    private readonly NotifyIcon tray = new();
    private bool exiting, ready, restarting;
    private int generation;
    private string? pendingForm;                       // the Loader's form across a restart for another model

    public MainForm(Options opts, ServerHost host, EventWaitHandle showSignal, EventWaitHandle quitSignal)
    {
        this.opts = opts; this.host = host; this.showSignal = showSignal;
        Text = "Strata GUI";
        Icon = LoadIcon();
        StartPosition = FormStartPosition.CenterScreen;
        Size = new Size(1280, 880);
        MinimumSize = new Size(420, 520);
        KeyPreview = true;
        var inner = new Panel { Dock = DockStyle.Fill, Padding = new Padding(40, 36, 40, 32), BackColor = loading.BackColor };
        var cancel = new Button { Text = L.T("Annulla e chiudi", "Cancel and close"), Dock = DockStyle.Bottom, Height = 44, FlatStyle = FlatStyle.System };
        cancel.Click += async (_, _) => await ShutDown(confirm: false);
        var spacer = new Panel { Dock = DockStyle.Top, Height = 16, BackColor = loading.BackColor };
        var spacer2 = new Panel { Dock = DockStyle.Bottom, Height = 12, BackColor = loading.BackColor };
        inner.Controls.Add(log); inner.Controls.Add(spacer); inner.Controls.Add(bar); inner.Controls.Add(sub); inner.Controls.Add(title);
        inner.Controls.Add(spacer2); inner.Controls.Add(cancel);
        loading.Controls.Add(inner);
        Controls.Add(web);
        Controls.Add(loading);
        title.Text = L.T("Avvio di Strata GUI…", "Starting Strata GUI…");
        title.AccessibleName = L.T("Stato", "Status");

        tray.Icon = Icon;
        tray.Text = "Strata GUI";
        var menu = new ContextMenuStrip();
        menu.Items.Add(L.T("Apri", "Open"), null, (_, _) => ShowWindow());
        menu.Items.Add(L.T("Ricarica con altri parametri…", "Reload with other settings…"), null, (_, _) => { ShowWindow(); OpenLoader(); });
        menu.Items.Add(new ToolStripSeparator());
        menu.Items.Add(L.T("Avvia solo server (per agenti)…", "Start a server only (for agents)…"), null, (_, _) => HeadlessFromTray());
        menu.Items.Add(L.T("Spegni", "Switch off"), null, async (_, _) => await ShutDown(confirm: true));
        ((ToolStripMenuItem)menu.Items[0]).Font = new Font(menu.Font, FontStyle.Bold);
        tray.ContextMenuStrip = menu;
        tray.DoubleClick += (_, _) => ShowWindow();
        tray.Visible = true;

        // a second StrataGUI.exe sets this signal: show the window
        new Thread(() => { while (showSignal.WaitOne()) { try { BeginInvoke(ShowWindow); } catch { return; } } }) { IsBackground = true }.Start();
        // StrataGUI.exe --spegni: the same as Spegni in the menu, without the questions
        new Thread(() => { if (quitSignal.WaitOne()) { try { BeginInvoke(async () => await ShutDown(confirm: false)); } catch { } } }) { IsBackground = true }.Start();
        Shown += async (_, _) => await Begin();
    }

    private static Icon LoadIcon()
    {
        using var s = typeof(MainForm).Assembly.GetManifestResourceStream("StrataApp.strata.ico");
        return s != null ? new Icon(s) : SystemIcons.Application;
    }

    private void Line(string text)
    {
        if (IsDisposed) return;
        if (InvokeRequired) { Ui(() => Line(text)); return; }
        log.AppendText(text.TrimEnd() + Environment.NewLine);
    }

    /// On the window's thread, unless the window is gone (a server's exit can arrive while the app closes).
    private void Ui(Action a)
    {
        if (IsDisposed || !IsHandleCreated) return;
        try { BeginInvoke(a); } catch (InvalidOperationException) { /* closing */ }
    }

    // ------------------------------------------------------------------ start or attach
    // The app is Strata's main interface: it starts the web server WITHOUT the model (Avvia-Strata.ps1 -perApp) and
    // shows the web Loader as its start screen - the models folder, the model, the profiles, every setting, the VRAM
    // to leave free, the predictions, "Valori sicuri" / "Machine Default", the configuration wizard, "Carica".  The old
    // native start dialog (StartForm) is only the fallback when the web server cannot start.
    private async Task Begin()
    {
        int wanted = opts.Port ?? 7232;
        List<RunningServer> running;
        try { running = await Task.Run(() => host.Running(wanted)); }
        catch (Exception e) { Fail(L.T($"Non riesco a interrogare Strata ({e.Message}). Controlla la cartella .venv.", $"Strata cannot be queried ({e.Message}). Check the .venv folder."), exit: true); return; }
        if (opts.Mock) running = running.Where(s => s.Port == wanted).ToList();
        if (running.Count > 0)
        {
            var s = running[0];
            var attach = new TaskDialogButton(L.T("Collegati al server in esecuzione", "Attach to the running server"));
            var restart = new TaskDialogButton(L.T("Cambia modello (spegne quel server e ne avvia uno nuovo)", "Change the model (stops that server and starts a new one)"));
            var page = new TaskDialogPage
            {
                Caption = "Strata GUI", Heading = L.T("Un server Strata è già acceso", "A Strata server is already running"),
                Text = L.T($"Un server Strata risponde su {s.Url}\nProfilo: {s.Profile ?? "(non indicato)"}\nModello: {s.Model} " +
                           $"({(s.Loaded ? "caricato" : "non ancora caricato")})",
                           $"A Strata server answers on {s.Url}\nProfile: {s.Profile ?? "(not said)"}\nModel: {s.Model} " +
                           $"({(s.Loaded ? "loaded" : "not loaded yet")})"),
                Buttons = { attach, restart, TaskDialogButton.Cancel }, Icon = TaskDialogIcon.Information,
            };
            var r = TaskDialog.ShowDialog(this, page);
            if (r == attach) { host.Attach(s); await WaitAndShow(attached: true); return; }
            if (r != restart) { exiting = true; Close(); return; }
            // "Cambia modello": that server stops (only its own tree: unload, then its pid file / port), then this
            // window starts its own and the Loader picks the model
            title.Text = L.T("Spengo il server attuale…", "Stopping the running server…");
            host.Attach(s);
            await host.Stop();
            await StartOwn(opts.Profile ?? s.Profile, s.Port, opts.Model, opts.VramGb);
            return;
        }
        await StartOwn(opts.Profile, opts.Port, opts.Model, opts.VramGb);
    }

    private async Task StartOwn(string? profile, int? port, string? model, double? vramGb)
    {
        title.Text = L.T("Avvio di Strata GUI…", "Starting Strata GUI…");
        sub.Text = L.T("Avvio il server web senza caricare il modello (pochi secondi): poi lo scegli e lo carichi nel Loader. " +
                       "Chiudere questa finestra lascia Strata GUI acceso nell'area di notifica.",
                       "Starting the web server without loading the model (a few seconds): then choose and load it in the Loader. " +
                       "Closing this window keeps Strata GUI running in the notification area.");
        loading.Visible = true; web.Visible = false; bar.Visible = true;
        if (model != null) AppState.SetLastModel(model);
        int gen = ++generation;                           // an earlier server's exit (a restart) is not this one's
        host.Start(profile, port, model, vramGb, Line, code => Ui(() => OnExit(gen, code)));
        await WaitAndShow(attached: false);
    }

    private void OnExit(int gen, int code)
    {
        if (exiting || restarting || gen != generation) return;
        if (!ready) { _ = FallBack(code); return; }
        Fail(L.T($"Il server Strata si è chiuso (codice {code}).", $"The Strata server closed (code {code})."), exit: true);
    }

    /// The web server did not start (no model yet, a model to prepare, a missing file, the port taken...): the native
    /// start dialog with the reason; its choice starts the server again.  The script's whole log stays in this window.
    private async Task FallBack(int code)
    {
        var reasons = log.Lines.Where(l => l.Contains("[X]")).Select(l => l.Replace("[X]", "").Trim()).TakeLast(8).ToList();
        string problem = L.T($"Il server web di Strata non è partito (codice {code})", $"Strata's web server did not start (code {code})") +
                         (reasons.Count > 0 ? ":\n• " + string.Join("\n• ", reasons) : ".") +
                         L.T("\nIl log completo è nella finestra dietro questa. Scegli qui la cartella, il modello o il profilo e riprova.",
                             "\nThe whole log is in the window behind this one. Choose the folder, the model or the profile here and try again.");
        ShowWindow();
        bar.Visible = false;
        title.Text = L.T("Il server non è partito", "The server did not start");
        using var f = new StartForm(host, opts.Profile, opts.Port, AppState.LastModel(), problem: problem);
        if (f.ShowDialog(this) != DialogResult.OK) { exiting = true; tray.Visible = false; Close(); return; }
        if (f.Headless)
        {
            AppState.SetLastModel(f.ModelId);
            host.StartHeadless(f.ProfileName!, f.Port, f.ModelId, f.VramGb);
            MessageBox.Show(this, L.T($"Il server parte in sfondo con il profilo «{f.ProfileName}» sulla porta {f.Port}, senza finestra.\n\n" +
                                       $"Indirizzo: http://127.0.0.1:{f.Port}/  (controllo: /health)\nPer fermarlo: Ferma-Strata.ps1 --port {f.Port}",
                                       $"The server starts in the background with the profile “{f.ProfileName}” on port {f.Port}, without a window.\n\n" +
                                       $"Address: http://127.0.0.1:{f.Port}/  (check: /health)\nTo stop it: Ferma-Strata.ps1 --port {f.Port}"),
                            L.T("Strata GUI - solo server", "Strata GUI - server only"), MessageBoxButtons.OK, MessageBoxIcon.Information);
            exiting = true; tray.Visible = false; Close(); return;
        }
        log.Clear();
        await StartOwn(f.ProfileName, f.Port, f.ModelId, f.VramGb);
    }

    /// The Loader saved another model: the server reads its tokenizer and name when it starts, so it starts again (the
    /// page applies the rest of its form once it is back).
    private async Task Restart(string? model, int? port)
    {
        if (restarting || exiting) return;
        restarting = true;
        generation++;                                     // the server stopped here is not "the server closed"
        try
        {
            ShowWindow();
            web.Visible = false; loading.Visible = true; bar.Visible = true;
            title.Text = L.T("Riavvio il server con il nuovo modello…", "Restarting the server with the new model…");
            sub.Text = L.T("Il server legge il tokenizer e il nome del modello quando parte: lo riavvio, poi il Loader carica il modello.",
                           "The server reads the model's tokenizer and name when it starts: it restarts, then the Loader loads the model.");
            await host.Stop();
            ready = false;
        }
        finally { restarting = false; }
        await StartOwn(null, port ?? host.Port, model, null);
    }

    private void Fail(string message, bool exit)
    {
        ShowWindow();
        MessageBox.Show(this, message, "Strata GUI", MessageBoxButtons.OK, MessageBoxIcon.Error);
        if (exit) { exiting = true; tray.Visible = false; Close(); }
    }

    private async Task WaitAndShow(bool attached)
    {
        // the web server answers in a few seconds (its checks first: up to a few minutes on a slow disk); the model is
        // not loaded - the Loader loads it - unless --subito asks for it now
        var start = DateTime.Now;
        int gen = generation;
        bool up = false;
        while (!exiting && gen == generation && (DateTime.Now - start).TotalMinutes < 10)
        {
            if (host.Port > 0) { (up, _) = await host.Health(); if (up) break; }
            await Task.Delay(500);
        }
        if (!up || exiting || gen != generation) return;
        if (opts.Now && !attached)
        {
            title.Text = L.T("Carico il modello…", "Loading the model…");
            sub.Text = L.T($"--subito: il modello si carica adesso (un minuto o due), poi si apre la chat. Server: http://127.0.0.1:{host.Port}/",
                           $"--subito: the model loads now (a minute or two), then the chat opens. Server: http://127.0.0.1:{host.Port}/");
            await host.LoadNow();
        }
        await ShowWeb(attached || opts.Now ? "" : "#loader");
    }

    private async Task ShowWeb(string hash)
    {
        var url = $"http://127.0.0.1:{host.Port}/{hash}";
        if (web.CoreWebView2 != null)                    // a restart: the same view, the new server
        {
            // a fresh document (the same URL but the hash would only scroll the old page)
            web.CoreWebView2.Navigate($"http://127.0.0.1:{host.Port}/?r={DateTime.Now.Ticks}{hash}");
            web.Visible = true; loading.Visible = false; ready = true;
            tray.Text = L.T($"Strata GUI · porta {host.Port}", $"Strata GUI · port {host.Port}");
            return;
        }
        try
        {
            string data = Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData), "Strata", "WebView2");
            var env = await CoreWebView2Environment.CreateAsync(null, data,
                new CoreWebView2EnvironmentOptions { Language = L.Code == "it" ? "it-IT" : "en-US" });
            await web.EnsureCoreWebView2Async(env);
        }
        catch (Exception e)
        {
            // no WebView2 runtime (Windows 10 without Edge's runtime, a damaged install): the browser instead
            ShowWindow();
            if (MessageBox.Show(this, L.T("WebView2 non è disponibile (" + e.Message + ").\n\nStrata GUI è acceso: aprirlo nel browser?\n" +
                                           $"({url} - per la finestra integrata installa «Microsoft Edge WebView2 Runtime»)",
                                           "WebView2 is not available (" + e.Message + ").\n\nStrata GUI is running: open it in the browser?\n" +
                                           $"({url} - for the window install the “Microsoft Edge WebView2 Runtime”)"),
                                "Strata GUI", MessageBoxButtons.YesNo, MessageBoxIcon.Warning) == DialogResult.Yes)
            {
                try { Process.Start(new ProcessStartInfo(url) { UseShellExecute = true }); } catch { }
            }
            title.Text = L.T("Strata GUI è acceso", "Strata GUI is running");
            sub.Text = L.T($"Aperto nel browser: {url}. L'icona nell'area di notifica lo spegne (tasto destro → Spegni).",
                           $"Open in the browser: {url}. The notification-area icon switches it off (right click → Switch off).");
            bar.Visible = false;
            ready = true;
            tray.Text = L.T($"Strata GUI · porta {host.Port}", $"Strata GUI · port {host.Port}");
            return;
        }
        var core = web.CoreWebView2;
        core.Settings.AreDevToolsEnabled = Debugger.IsAttached;
        core.Settings.IsStatusBarEnabled = false;
        core.NewWindowRequested += (_, e) =>      // links to other sites: the default browser
        {
            e.Handled = true;
            try { Process.Start(new ProcessStartInfo(e.Uri) { UseShellExecute = true }); } catch { }
        };
        core.DocumentTitleChanged += (_, _) => Text = core.DocumentTitle is { Length: > 0 } t && t != "Strata GUI" ? $"Strata GUI - {t}" : "Strata GUI";
        core.WebMessageReceived += async (_, e) => await OnPageMessage(e);
        core.NavigationCompleted += (_, _) =>      // after a restart: the page loads the rest of its form
        {
            if (pendingForm == null) return;
            string f = pendingForm;
            pendingForm = null;
            core.PostWebMessageAsJson("{\"type\":\"pendingForm\",\"form\":" + f + "}");
        };
        web.Source = new Uri(url);
        web.Visible = true;
        loading.Visible = false;
        ready = true;
        tray.Text = L.T($"Strata GUI · porta {host.Port}", $"Strata GUI · port {host.Port}");
    }

    /// What the page asks the app (serve/web/loader.js, only inside this window): the native folder picker, and a
    /// restart when the Loader saved another model.
    private async Task OnPageMessage(CoreWebView2WebMessageReceivedEventArgs e)
    {
        JsonElement m;
        try { using var doc = JsonDocument.Parse(e.WebMessageAsJson); m = doc.RootElement.Clone(); }
        catch { return; }
        string? type = m.TryGetProperty("type", out var t) && t.ValueKind == JsonValueKind.String ? t.GetString() : null;
        if (type == "pickFolder")
        {
            using var d = new FolderBrowserDialog { Description = L.T("La cartella dei modelli GGUF", "The GGUF models folder"), UseDescriptionForTitle = true, ShowNewFolderButton = false };
            if (m.TryGetProperty("initial", out var ini) && ini.ValueKind == JsonValueKind.String && Directory.Exists(ini.GetString()))
                d.InitialDirectory = ini.GetString()!;
            string? path = d.ShowDialog(this) == DialogResult.OK ? d.SelectedPath : null;
            web.CoreWebView2?.PostWebMessageAsJson(JsonSerializer.Serialize(new { type = "folder", path }));
        }
        else if (type == "restart")
        {
            string? model = m.TryGetProperty("model", out var mo) && mo.ValueKind == JsonValueKind.String ? mo.GetString() : null;
            int? port = m.TryGetProperty("port", out var po) && po.ValueKind == JsonValueKind.Number ? po.GetInt32() : null;
            pendingForm = m.TryGetProperty("form", out var fo) && fo.ValueKind == JsonValueKind.Object ? fo.GetRawText() : null;
            await Restart(model, port);
        }
    }
    private void OpenLoader()
    {
        if (ready) _ = web.CoreWebView2?.ExecuteScriptAsync("location.hash = 'loader'");
    }

    private void ShowWindow()
    {
        if (IsDisposed) return;
        Show();
        if (WindowState == FormWindowState.Minimized) WindowState = FormWindowState.Normal;
        Activate();
    }

    private void HeadlessFromTray()
    {
        ShowWindow();
        using var f = new StartForm(host, host.ProfileName, null, AppState.LastModel(), headlessOnly: true);
        if (f.ShowDialog(this) != DialogResult.OK) return;
        host.StartHeadless(f.ProfileName!, f.Port, f.ModelId, f.VramGb);
        MessageBox.Show(this, L.T($"Lo script avvia un server in sfondo con «{f.ProfileName}» sulla porta {f.Port}. Se un server " +
                                   "Strata è già acceso, lo segnala e non ne avvia un altro.",
                                   $"The script starts a server in the background with “{f.ProfileName}” on port {f.Port}. If a Strata " +
                                   "server already runs, it says so and starts no other one."), "Strata GUI", MessageBoxButtons.OK,
                        MessageBoxIcon.Information);
    }

    // ------------------------------------------------------------------ closing: the tray keeps it running
    protected override void OnFormClosing(FormClosingEventArgs e)
    {
        // the X, Alt+F4, a WM_CLOSE from another program: hide (Strata keeps running); Windows shutting down: close
        if (!exiting && e.CloseReason is CloseReason.UserClosing or CloseReason.TaskManagerClosing or CloseReason.None)
        {
            e.Cancel = true;
            Hide();
            HintOnce();
            return;
        }
        base.OnFormClosing(e);
    }

    private void HintOnce()
    {
        if (AppState.Flag("trayHint")) return;
        tray.ShowBalloonTip(6000, L.T("Strata GUI è ancora acceso", "Strata GUI is still running"),
                            L.T("Spegnilo dall'icona nell'area di notifica (tasto destro → Spegni).",
                                "Switch it off from the notification-area icon (right click → Switch off)."), ToolTipIcon.Info);
        AppState.SetFlag("trayHint");
    }

    private async Task ShutDown(bool confirm)
    {
        if (exiting) return;
        if (confirm && !host.Owned && host.Port > 0 &&
            MessageBox.Show(this, L.T($"Il server sulla porta {host.Port} non è stato avviato da questa finestra. Spegnerlo comunque?",
                                       $"The server on port {host.Port} was not started by this window. Switch it off anyway?"),
                            "Strata GUI", MessageBoxButtons.YesNo, MessageBoxIcon.Question) != DialogResult.Yes)
            return;
        exiting = true;
        ShowWindow();
        web.Visible = false; loading.Visible = true;
        title.Text = L.T("Spengo Strata GUI…", "Switching Strata GUI off…");
        sub.Text = L.T("Scarico il modello e chiudo server e motore; poi controllo che la memoria sia tornata libera.",
                       "Unloading the model and closing the server and the engine; then checking that the memory came back.");
        (double before, double after) = (0, 0);
        if (host.Port > 0) (before, after) = await host.Stop();
        tray.Visible = false;
        if (confirm && host.Port > 0)
            MessageBox.Show(this, L.T($"Strata GUI è spento.\n\nRAM disponibile: {before:F1} GiB prima, {after:F1} GiB adesso " +
                                       $"({after - before:+0.0;-0.0} GiB).",
                                       $"Strata GUI is off.\n\nRAM available: {before:F1} GiB before, {after:F1} GiB now " +
                                       $"({after - before:+0.0;-0.0} GiB)."), "Strata GUI", MessageBoxButtons.OK, MessageBoxIcon.Information);
        Close();
    }

    protected override void OnFormClosed(FormClosedEventArgs e)
    {
        tray.Visible = false;
        tray.Dispose();
        host.Dispose();                                  // the job: whatever this window started ends with it
        base.OnFormClosed(e);
    }

    protected override bool ProcessCmdKey(ref Message msg, Keys keyData)
    {
        if (keyData == (Keys.Control | Keys.R) && ready) { web.Reload(); return true; }
        return base.ProcessCmdKey(ref msg, keyData);
    }
}
