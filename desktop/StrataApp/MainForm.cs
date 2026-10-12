// The window: a loading screen while the server starts, then the web app in WebView2; the notification-area icon
// keeps Strata running when the window is closed (Apri, Ricarica con altri parametri…, Avvia solo server…, Spegni).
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
    private bool exiting, ready;

    public MainForm(Options opts, ServerHost host, EventWaitHandle showSignal, EventWaitHandle quitSignal)
    {
        this.opts = opts; this.host = host; this.showSignal = showSignal;
        Text = "Strata";
        Icon = LoadIcon();
        StartPosition = FormStartPosition.CenterScreen;
        Size = new Size(1280, 880);
        MinimumSize = new Size(420, 520);
        KeyPreview = true;
        var inner = new Panel { Dock = DockStyle.Fill, Padding = new Padding(40, 36, 40, 32), BackColor = loading.BackColor };
        var cancel = new Button { Text = "Annulla e chiudi", Dock = DockStyle.Bottom, Height = 44, FlatStyle = FlatStyle.System };
        cancel.Click += async (_, _) => await ShutDown(confirm: false);
        var spacer = new Panel { Dock = DockStyle.Top, Height = 16, BackColor = loading.BackColor };
        var spacer2 = new Panel { Dock = DockStyle.Bottom, Height = 12, BackColor = loading.BackColor };
        inner.Controls.Add(log); inner.Controls.Add(spacer); inner.Controls.Add(bar); inner.Controls.Add(sub); inner.Controls.Add(title);
        inner.Controls.Add(spacer2); inner.Controls.Add(cancel);
        loading.Controls.Add(inner);
        Controls.Add(web);
        Controls.Add(loading);
        title.Text = "Avvio di Strata…";
        title.AccessibleName = "Stato";

        tray.Icon = Icon;
        tray.Text = "Strata";
        var menu = new ContextMenuStrip();
        menu.Items.Add("Apri", null, (_, _) => ShowWindow());
        menu.Items.Add("Ricarica con altri parametri…", null, (_, _) => { ShowWindow(); OpenLoader(); });
        menu.Items.Add(new ToolStripSeparator());
        menu.Items.Add("Avvia solo server (per agenti)…", null, (_, _) => HeadlessFromTray());
        menu.Items.Add("Spegni", null, async (_, _) => await ShutDown(confirm: true));
        ((ToolStripMenuItem)menu.Items[0]).Font = new Font(menu.Font, FontStyle.Bold);
        tray.ContextMenuStrip = menu;
        tray.DoubleClick += (_, _) => ShowWindow();
        tray.Visible = true;

        // a second StrataPannello.exe sets this signal: show the window
        new Thread(() => { while (showSignal.WaitOne()) { try { BeginInvoke(ShowWindow); } catch { return; } } }) { IsBackground = true }.Start();
        // StrataPannello.exe --spegni: the same as Spegni in the menu, without the questions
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
        if (InvokeRequired) { BeginInvoke(() => Line(text)); return; }
        log.AppendText(text.TrimEnd() + Environment.NewLine);
    }

    // ------------------------------------------------------------------ start or attach
    private async Task Begin()
    {
        int wanted = opts.Port ?? 7232;
        List<RunningServer> running;
        try { running = await Task.Run(() => host.Running(wanted)); }
        catch (Exception e) { Fail($"Non riesco a interrogare Strata ({e.Message}). Controlla la cartella .venv.", exit: true); return; }
        if (opts.Mock) running = running.Where(s => s.Port == wanted).ToList();
        string? profile = opts.Profile;
        int port = wanted;
        string? model = null;
        double? vramGb = null;
        bool chosen = false;
        if (running.Count > 0)
        {
            var s = running[0];
            var attach = new TaskDialogButton("Collegati al server in esecuzione");
            var restart = new TaskDialogButton("Cambia modello (spegne quel server e ne avvia uno nuovo)");
            var page = new TaskDialogPage
            {
                Caption = "Strata", Heading = "Strata è già acceso",
                Text = $"Un server Strata risponde su {s.Url}\nProfilo: {s.Profile ?? "(non indicato)"}\nModello: {s.Model} " +
                       $"({(s.Loaded ? "caricato" : "non ancora caricato")})",
                Buttons = { attach, restart, TaskDialogButton.Cancel }, Icon = TaskDialogIcon.Information,
            };
            var r = TaskDialog.ShowDialog(this, page);
            if (r == attach) { host.Attach(s); await WaitAndShow(attached: true); return; }
            if (r != restart) { exiting = true; Close(); return; }
            // "Cambia modello": the model first, then that server (only its own tree: unload, then its pid file / port)
            using var pick = new StartForm(host, s.Profile ?? profile, s.Port, AppState.LastModel());
            if (pick.ShowDialog(this) != DialogResult.OK) { exiting = true; Close(); return; }
            title.Text = "Spengo il server attuale…";
            host.Attach(s);
            await host.Stop();
            profile = pick.ProfileName; port = pick.Port; model = pick.ModelId; vramGb = pick.VramGb;
            chosen = true;
        }
        if (!chosen && (!opts.Now || profile == null))
        {
            using var f = new StartForm(host, profile, opts.Port, AppState.LastModel());
            if (f.ShowDialog(this) != DialogResult.OK) { exiting = true; Close(); return; }
            profile = f.ProfileName; port = f.Port; model = f.ModelId; vramGb = f.VramGb;
            if (f.Headless)
            {
                AppState.SetLastModel(model);
                host.StartHeadless(profile!, port, model, vramGb);
                MessageBox.Show(this, $"Il server parte in sfondo con il profilo «{profile}» sulla porta {port}, senza finestra.\n\n" +
                                      $"Indirizzo: http://127.0.0.1:{port}/  (controllo: /health)\nPer fermarlo: Ferma-Strata.ps1 --port {port}",
                                "Strata - solo server", MessageBoxButtons.OK, MessageBoxIcon.Information);
                exiting = true; Close(); return;
            }
        }
        if (!opts.Mock)
        {
            title.Text = "Controllo memoria e VRAM…";
            sub.Text = $"Profilo «{profile}» · porta {port}: gli stessi controlli del Loader (15% della RAM e del commit liberi).";
            string? problem = await Task.Run(() => host.Check(profile!, port, model, vramGb));
            if (problem != null)
            {
                MessageBox.Show(this, "Strata non si avvia con questo profilo:\n\n" + problem, "Strata - memoria insufficiente",
                                MessageBoxButtons.OK, MessageBoxIcon.Warning);
                exiting = true; Close(); return;
            }
        }
        title.Text = "Avvio di Strata…";
        sub.Text = $"Profilo «{profile}» · porta {port}. Il modello si carica in un minuto o due; chiudere questa finestra lo lascia acceso nell'area di notifica.";
        if (model != null) AppState.SetLastModel(model);
        host.Start(profile!, port, model, vramGb, Line, code => BeginInvoke(() => OnExit(code)));
        await WaitAndShow(attached: false);
    }

    private void OnExit(int code)
    {
        if (exiting) return;
        Fail(ready ? $"Il server Strata si è chiuso (codice {code})." :
             $"Strata non è partito (codice {code}).\n\n" + string.Join("\n", log.Lines.Where(l => l.Contains("[X]")).TakeLast(8)),
             exit: true);
    }

    private void Fail(string message, bool exit)
    {
        ShowWindow();
        MessageBox.Show(this, message, "Strata", MessageBoxButtons.OK, MessageBoxIcon.Error);
        if (exit) { exiting = true; tray.Visible = false; Close(); }
    }

    private async Task WaitAndShow(bool attached)
    {
        var start = DateTime.Now;
        bool up = false;
        while (!exiting && (DateTime.Now - start).TotalMinutes < 30)
        {
            var (u, loaded) = await host.Health();
            up = u;
            if (up && (loaded || attached || opts.Mock)) break;
            await Task.Delay(1000);
        }
        if (!up || exiting) return;
        await ShowWeb();
    }

    private async Task ShowWeb()
    {
        try
        {
            string data = Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData), "Strata", "WebView2");
            var env = await CoreWebView2Environment.CreateAsync(null, data,
                new CoreWebView2EnvironmentOptions { Language = System.Globalization.CultureInfo.CurrentUICulture.Name });
            await web.EnsureCoreWebView2Async(env);
        }
        catch (Exception e)
        {
            // no WebView2 runtime (Windows 10 without Edge's runtime, a damaged install): the browser instead
            ShowWindow();
            var url = $"http://127.0.0.1:{host.Port}/";
            if (MessageBox.Show(this, "WebView2 non è disponibile (" + e.Message + ").\n\nStrata è acceso: aprirlo nel browser?\n" +
                                      $"({url} - per la finestra integrata installa «Microsoft Edge WebView2 Runtime»)",
                                "Strata", MessageBoxButtons.YesNo, MessageBoxIcon.Warning) == DialogResult.Yes)
            {
                try { Process.Start(new ProcessStartInfo(url) { UseShellExecute = true }); } catch { }
            }
            title.Text = "Strata è acceso";
            sub.Text = $"Aperto nel browser: {url}. L'icona nell'area di notifica lo spegne (tasto destro → Spegni).";
            bar.Visible = false;
            ready = true;
            tray.Text = $"Strata · porta {host.Port}";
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
        core.DocumentTitleChanged += (_, _) => Text = core.DocumentTitle is { Length: > 0 } t && t != "Strata" ? $"Strata - {t}" : "Strata";
        web.Source = new Uri($"http://127.0.0.1:{host.Port}/");
        web.Visible = true;
        loading.Visible = false;
        ready = true;
        tray.Text = $"Strata · porta {host.Port}";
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
        MessageBox.Show(this, $"Lo script avvia un server in sfondo con «{f.ProfileName}» sulla porta {f.Port}. Se un server " +
                              "Strata è già acceso, lo segnala e non ne avvia un altro.", "Strata", MessageBoxButtons.OK,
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
        tray.ShowBalloonTip(6000, "Strata è ancora acceso", "Spegnilo dall'icona nell'area di notifica (tasto destro → Spegni).", ToolTipIcon.Info);
        AppState.SetFlag("trayHint");
    }

    private async Task ShutDown(bool confirm)
    {
        if (exiting) return;
        if (confirm && !host.Owned && host.Port > 0 &&
            MessageBox.Show(this, $"Il server sulla porta {host.Port} non è stato avviato da questa finestra. Spegnerlo comunque?",
                            "Strata", MessageBoxButtons.YesNo, MessageBoxIcon.Question) != DialogResult.Yes)
            return;
        exiting = true;
        ShowWindow();
        web.Visible = false; loading.Visible = true;
        title.Text = "Spengo Strata…";
        sub.Text = "Scarico il modello e chiudo server e motore; poi controllo che la memoria sia tornata libera.";
        (double before, double after) = (0, 0);
        if (host.Port > 0) (before, after) = await host.Stop();
        tray.Visible = false;
        if (confirm && host.Port > 0)
            MessageBox.Show(this, $"Strata è spento.\n\nRAM disponibile: {before:F1} GiB prima, {after:F1} GiB adesso " +
                                  $"({after - before:+0.0;-0.0} GiB).", "Strata", MessageBoxButtons.OK, MessageBoxIcon.Information);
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
