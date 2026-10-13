// The native start dialog, now only the fallback when the web server cannot start (the reason on top) and the tray's
// "Avvia solo server": the models folder (asked first while it is not set), the model (with its status for Strata),
// the load profile (with its summary), the VRAM to leave free, the port; start with the window, or the server only.
// Everything else (and the same again) is in the web Loader that the app shows as its start screen.
using System.Text.Json;
using System.Text.Json.Nodes;

namespace StrataApp;

/// The app's per-user state (app-state.json next to the Loader's profiles: $STRATA_LOADER_DATA, else
/// %APPDATA%\StrataPannello): the model used last time, the hints shown.  The file of earlier versions
/// (%LOCALAPPDATA%\Strata\app-state.json) is copied over once; WebView2's cache stays in %LOCALAPPDATA%\Strata.
internal static class AppState
{
    public static string DataDir => Environment.GetEnvironmentVariable("STRATA_LOADER_DATA") is { Length: > 0 } d ? d :
        Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.ApplicationData), "StrataPannello");
    public static string PathName => Path.Combine(DataDir, "app-state.json");
    public static string LegacyPath => Path.Combine(Environment.GetEnvironmentVariable("LOCALAPPDATA") is { Length: > 0 } l ? l :
                                                    Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData),
                                                    "Strata", "app-state.json");
    private static bool migrated;

    /// Copies the old file once (a copy: the old one stays, so an older app still finds it).
    public static void Migrate()
    {
        if (migrated) return;
        migrated = true;
        try
        {
            if (!File.Exists(PathName) && File.Exists(LegacyPath))
            {
                Directory.CreateDirectory(DataDir);
                File.Copy(LegacyPath, PathName);
            }
        }
        catch { /* only a convenience */ }
    }
    private static JsonObject Load()
    {
        Migrate();
        try { return JsonNode.Parse(File.ReadAllText(PathName)) as JsonObject ?? new JsonObject(); }
        catch { return new JsonObject(); }
    }
    private static void Save(JsonObject o)
    {
        try { Directory.CreateDirectory(Path.GetDirectoryName(PathName)!); File.WriteAllText(PathName, o.ToJsonString()); }
        catch { /* only a convenience */ }
    }
    public static string? LastModel() => Load()["lastModel"]?.GetValue<string>();
    public static void SetLastModel(string? id) { var o = Load(); o["lastModel"] = id; Save(o); }
    public static bool Flag(string name) { try { return Load()[name]?.GetValue<bool>() == true; } catch { return false; } }
    public static void SetFlag(string name) { var o = Load(); o[name] = true; Save(o); }
}

internal sealed class StartForm : Form
{
    public string? ProfileName { get; private set; }
    public int Port { get; private set; }
    public bool Headless { get; private set; }
    public bool HeadlessOnly { get; }
    public string? ModelId { get; private set; }         // the chosen model (null: the profile's / default)
    public double? VramGb { get; private set; }          // the VRAM to leave free when changed here (null: the profile's)

    private readonly ServerHost host;
    private readonly string? wanted;
    private readonly int? portOverride;
    private readonly string? lastModel;
    private static readonly Font Big = new("Segoe UI", 11f);
    private readonly TableLayoutPanel grid = new() { Dock = DockStyle.Fill, ColumnCount = 1, AutoScroll = true, Padding = new Padding(24, 16, 24, 8) };
    // the folder prompt
    private readonly TableLayoutPanel folderBox = new() { Anchor = AnchorStyles.Left | AnchorStyles.Right, AutoSize = true, AutoSizeMode = AutoSizeMode.GrowAndShrink,
                                                          ColumnCount = 1, Padding = new Padding(14), BackColor = Color.FromArgb(255, 246, 224) };
    private readonly TextBox folder = new() { Dock = DockStyle.Fill, Font = Big };
    private readonly Label folderErr = new() { AutoSize = true, ForeColor = Color.FromArgb(176, 26, 46), MaximumSize = new Size(760, 0) };
    private readonly FlowLayoutPanel suggest = new() { AutoSize = true, AutoSizeMode = AutoSizeMode.GrowAndShrink, MaximumSize = new Size(800, 0), WrapContents = true };
    // the model
    private readonly ComboBox models = new() { DropDownStyle = ComboBoxStyle.DropDownList, Dock = DockStyle.Top, Font = Big };
    private readonly Label modelWhy = new() { AutoSize = true, MaximumSize = new Size(780, 0), ForeColor = Color.FromArgb(48, 48, 48) };
    private readonly CheckBox makeDefault = new() { Text = L.T("Usa come modello predefinito per il server", "Use as the default server model"), AutoSize = true, MinimumSize = new Size(0, 32) };
    private readonly Label folderLine = new() { AutoSize = true, ForeColor = Color.FromArgb(90, 90, 90), MaximumSize = new Size(620, 0) };
    // profile, VRAM, port
    private readonly ComboBox list = new() { DropDownStyle = ComboBoxStyle.DropDownList, Dock = DockStyle.Top, Font = Big };
    private readonly NumericUpDown vram = new() { Minimum = 0.5m, Maximum = 48, Increment = 0.25m, DecimalPlaces = 2, Width = 120, Font = Big };
    private readonly Label vramHint = new() { AutoSize = true, MaximumSize = new Size(620, 0), ForeColor = Color.FromArgb(90, 90, 90),
                                              Text = L.T("Gli esperti prendono la VRAM che resta. Più VRAM libera: meno esperti sulla GPU (un po' più lento) e meno commit. Sotto 1 GB il desktop può restare senza.",
                                                          "The experts take the VRAM that is left. More VRAM free: fewer experts on the GPU (a little slower) and less commit. Below 1 GB the desktop can run short.") };
    private readonly NumericUpDown port = new() { Minimum = 1, Maximum = 65535, Value = 7232, Width = 120, Font = Big };
    private readonly Button ok, headless;
    private List<Profile> profiles = new();
    private ModelsState? state;
    private bool vramTouched, loading;

    public StartForm(ServerHost host, string? wanted, int? portOverride, string? lastModel, bool headlessOnly = false,
                     string? problem = null)
    {
        this.host = host; this.wanted = wanted; this.portOverride = portOverride; this.lastModel = lastModel;
        HeadlessOnly = headlessOnly;
        Text = L.T("Strata GUI - avvio", "Strata GUI - start");
        FormBorderStyle = FormBorderStyle.Sizable; MaximizeBox = false; MinimizeBox = false;
        StartPosition = FormStartPosition.CenterParent;
        AutoScaleMode = AutoScaleMode.Dpi;
        Font = new Font("Segoe UI", 10.5f);
        ClientSize = new Size(880, 720);
        MinimumSize = new Size(560, 480);

        // the folder prompt: shown first while no readable folder is set
        var fl = folderBox;
        fl.Controls.Add(new Label { Text = L.T("Prima di continuare: dove sono i tuoi modelli?", "Before going on: where are your models?"), AutoSize = true, Font = new Font("Segoe UI", 12.5f, FontStyle.Bold) });
        fl.Controls.Add(new Label { Text = L.T("La cartella dei modelli GGUF (LM Studio, la cache di Hugging Face o una cartella qualsiasi). Strata GUI legge solo le intestazioni dei file e dice quali modelli può eseguire.",
                                                 "The GGUF models folder (LM Studio, the Hugging Face cache or any folder). Strata GUI reads only the files' headers and says which models it can run."),
                                    AutoSize = true, MaximumSize = new Size(780, 0), Padding = new Padding(0, 4, 0, 8) });
        var row = new TableLayoutPanel { Anchor = AnchorStyles.Left | AnchorStyles.Right, AutoSize = true, ColumnCount = 3 };
        row.ColumnStyles.Add(new ColumnStyle(SizeType.Percent, 100));
        row.ColumnStyles.Add(new ColumnStyle(SizeType.AutoSize));
        row.ColumnStyles.Add(new ColumnStyle(SizeType.AutoSize));
        var browse = new Button { Text = L.T("Sfoglia…", "Browse…"), AutoSize = true, MinimumSize = new Size(110, 40) };
        var use = new Button { Text = L.T("Usa questa cartella", "Use this folder"), AutoSize = true, MinimumSize = new Size(170, 40) };
        row.Controls.Add(folder, 0, 0); row.Controls.Add(browse, 1, 0); row.Controls.Add(use, 2, 0);
        fl.Controls.Add(row);
        fl.Controls.Add(folderErr);
        fl.Controls.Add(suggest);
        browse.Click += (_, _) =>
        {
            using var d = new FolderBrowserDialog { Description = L.T("La cartella dei modelli GGUF", "The GGUF models folder"), UseDescriptionForTitle = true, ShowNewFolderButton = false };
            if (Directory.Exists(folder.Text)) d.InitialDirectory = folder.Text;
            if (d.ShowDialog(this) == DialogResult.OK) { folder.Text = d.SelectedPath; SaveFolder(); }
        };
        use.Click += (_, _) => SaveFolder();

        Label H(string t) => new() { Text = t, AutoSize = true, Font = new Font("Segoe UI", 10.5f, FontStyle.Bold), Padding = new Padding(0, 10, 0, 4) };
        grid.ColumnStyles.Add(new ColumnStyle(SizeType.Percent, 100));
        if (problem != null)
            grid.Controls.Add(new Label { Text = problem, AutoSize = true, MaximumSize = new Size(800, 0), Padding = new Padding(10),
                                          BackColor = Color.FromArgb(253, 236, 238), ForeColor = Color.FromArgb(140, 20, 36),
                                          AccessibleRole = AccessibleRole.Alert });
        grid.Controls.Add(folderBox);
        grid.Controls.Add(H(L.T("Modello", "Model")));
        grid.Controls.Add(models);
        grid.Controls.Add(modelWhy);
        var mrow = new FlowLayoutPanel { AutoSize = true, Dock = DockStyle.Top, WrapContents = true };
        var change = new Button { Text = L.T("Cambia cartella…", "Change folder…"), AutoSize = true, MinimumSize = new Size(150, 36) };
        change.Click += (_, _) => { folderBox.Visible = true; folder.Focus(); };
        mrow.Controls.Add(makeDefault); mrow.Controls.Add(change); mrow.Controls.Add(folderLine);
        grid.Controls.Add(mrow);
        grid.Controls.Add(H(L.T("Profilo di carico", "Load profile")));
        grid.Controls.Add(list);
        grid.Controls.Add(new Label { Text = L.T("I profili si creano e si scelgono come predefiniti nel Loader (Carica modello).", "Profiles are made and made the default in the Loader."), AutoSize = true, ForeColor = Color.FromArgb(90, 90, 90) });
        grid.Controls.Add(H(L.T("VRAM da lasciare libera (GB)", "VRAM to leave free (GB)")));
        var vrow = new FlowLayoutPanel { AutoSize = true, Dock = DockStyle.Top, WrapContents = true };
        vrow.Controls.Add(vram); vrow.Controls.Add(vramHint);
        grid.Controls.Add(vrow);
        grid.Controls.Add(H(L.T("Porta", "Port")));
        grid.Controls.Add(port);

        var buttons = new FlowLayoutPanel { Dock = DockStyle.Bottom, Height = 64, FlowDirection = FlowDirection.RightToLeft, Padding = new Padding(16, 10, 16, 10) };
        ok = new Button { Text = HeadlessOnly ? L.T("Avvia solo server", "Start a server only") : L.T("Avvia", "Start"), AutoSize = true, MinimumSize = new Size(150, 44), DialogResult = DialogResult.OK };
        headless = new Button { Text = L.T("Avvia solo server", "Start a server only"), AutoSize = true, MinimumSize = new Size(200, 44) };
        var cancel = new Button { Text = L.T("Esci", "Quit"), AutoSize = true, MinimumSize = new Size(100, 44), DialogResult = DialogResult.Cancel };
        buttons.Controls.Add(ok);
        if (!HeadlessOnly) buttons.Controls.Add(headless);
        buttons.Controls.Add(cancel);
        Controls.Add(grid);
        Controls.Add(buttons);
        AcceptButton = ok; CancelButton = cancel;
        headless.Click += (_, _) => { Headless = true; if (Finish()) DialogResult = DialogResult.OK; };
        ok.Click += (_, _) => { Headless = HeadlessOnly; if (!Finish()) DialogResult = DialogResult.None; };
        list.SelectedIndexChanged += (_, _) => OnProfile();
        models.SelectedIndexChanged += (_, _) => OnModel();
        vram.ValueChanged += (_, _) => { if (!loading) vramTouched = true; };
        Load += (_, _) => Reload();
    }

    private void Reload()
    {
        loading = true;
        string def = "builtin:safe";
        try { (profiles, def) = host.Profiles(); }
        catch (Exception e) { profiles = new() { new Profile("builtin:safe", "Valori sicuri", 7232, "", true) }; modelWhy.Text = L.T("Profili non letti: ", "Profiles not read: ") + e.Message; }
        list.Items.Clear();
        foreach (var p in profiles)
            list.Items.Add($"{p.Name}{(p.Id == def ? L.T("  ★ predefinito", "  ★ default") : "")}{(p.Summary.Length > 0 ? "  —  " + p.Summary : "")}");
        int i = profiles.FindIndex(p => wanted != null ? string.Equals(p.Name, wanted, StringComparison.OrdinalIgnoreCase) : p.Id == def);
        list.SelectedIndex = Math.Max(0, i);
        if (portOverride != null) port.Value = portOverride.Value;
        LoadModels(false);
        loading = false;
    }

    private void LoadModels(bool rescan)
    {
        try { state = host.Models(rescan); }
        catch (Exception e) { state = null; modelWhy.Text = L.T("Cartella dei modelli non letta: ", "Models folder not read: ") + e.Message; }
        bool unset = state == null || !state.DirSet || !state.DirOk;
        folderBox.Visible = unset;
        folder.Text = state?.Dir ?? folder.Text;
        folderErr.Text = state?.DirSet == true ? state.DirError ?? "" : "";
        suggest.Controls.Clear();
        foreach (var s in state?.Suggestions ?? new())
        {
            var b = new Button { Text = s, AutoSize = true, MinimumSize = new Size(0, 36), Font = new Font("Consolas", 10f) };
            b.Click += (_, _) => { folder.Text = s; folder.Focus(); };
            suggest.Controls.Add(b);
        }
        folderLine.Text = state?.Dir is { } d && !unset ? L.T($"Cartella: {d}", $"Folder: {d}") : "";
        models.Items.Clear();
        var usable = (state?.Models ?? new()).Where(m => m.Status != "incompatible").ToList();
        foreach (var m in usable) models.Items.Add(m);
        int bad = (state?.Models ?? new()).Count - usable.Count;
        if (models.Items.Count == 0)
            modelWhy.Text = unset ? L.T("Imposta la cartella dei modelli qui sopra.", "Set the models folder above.") :
                L.T($"Nessun modello che Strata possa eseguire in questa cartella ({bad} non compatibili: vedi il Loader).",
                    $"No model Strata can run is in this folder ({bad} not compatible: see the Loader).");
        // the model used last time, else the profile's, else the default server model
        string? want = lastModel ?? Prof()?.Model ?? state?.DefaultModel;
        int k = usable.FindIndex(m => string.Equals(m.Id, want, StringComparison.OrdinalIgnoreCase));
        if (k < 0) k = usable.FindIndex(m => string.Equals(m.Id, state?.DefaultModel, StringComparison.OrdinalIgnoreCase));
        if (k < 0) k = usable.FindIndex(m => m.Status == "ready");
        if (models.Items.Count > 0) models.SelectedIndex = Math.Max(0, k);
        OnModel();
        if (unset) folder.Focus();
    }

    private Profile? Prof() => list.SelectedIndex >= 0 && list.SelectedIndex < profiles.Count ? profiles[list.SelectedIndex] : null;
    private ModelInfo? Model() => models.SelectedItem as ModelInfo;

    private void OnProfile()
    {
        var p = Prof();
        if (p == null) return;
        if (portOverride == null) port.Value = Math.Clamp(p.Port, 1, 65535);
        loading = true;
        vram.Value = Math.Clamp((decimal)((p.VramReserveMib ?? 6144) / 1024.0), vram.Minimum, vram.Maximum);
        loading = false;
        vramTouched = false;
    }

    private void OnModel()
    {
        var m = Model();
        bool ready = m?.Status == "ready";
        ok.Enabled = headless.Enabled = ready && folderBox.Visible == false;
        if (m == null) { makeDefault.Enabled = false; return; }
        makeDefault.Enabled = true;
        makeDefault.Checked = string.Equals(state?.DefaultModel, m.Id, StringComparison.OrdinalIgnoreCase);
        modelWhy.Text = m.Status switch
        {
            "ready" => L.T($"Pronto per Strata.{(m.Current ? " È il modello della configurazione di base." : "")}",
                            $"Ready for Strata.{(m.Current ? " It is the base config's model." : "")}"),
            "prepare" => L.T($"Da preparare: {m.Reason}. Preparalo nel Loader («Prepara») oppure con Avvia-Strata.ps1 --model \"{m.Id}\" -Prepara.",
                              $"To prepare: {m.Reason}. Prepare it in the Loader (Prepare) or with Avvia-Strata.ps1 --model \"{m.Id}\" -Prepara."),
            _ => m.Reason,
        };
    }

    private void SaveFolder()
    {
        folderErr.Text = "";
        string p = folder.Text.Trim().Trim('"');
        if (p.Length == 0) { folderErr.Text = L.T("Scrivi il percorso della cartella o usa «Sfoglia…».", "Write the folder's path or use Browse…."); return; }
        if (!Path.IsPathRooted(p)) { folderErr.Text = L.T("Serve un percorso completo (per esempio C:\\…).", "A full path is needed (for example C:\\…)."); return; }
        string? err;
        try { err = host.SetModelsDir(p); }
        catch (Exception e) { err = e.Message; }
        if (err != null) { folderErr.Text = err; return; }
        LoadModels(true);
    }

    private bool Finish()
    {
        var m = Model();
        if (m == null || m.Status != "ready") return false;
        ProfileName = Prof()?.Name ?? "Valori sicuri";
        Port = (int)port.Value;
        ModelId = m.Id;
        VramGb = vramTouched ? (double)vram.Value : null;
        if (makeDefault.Checked && !string.Equals(state?.DefaultModel, m.Id, StringComparison.OrdinalIgnoreCase))
        {
            string? err = host.SetDefaultModel(m.Id);
            if (err != null) MessageBox.Show(this, err, "Strata GUI", MessageBoxButtons.OK, MessageBoxIcon.Warning);
        }
        return true;
    }
}
