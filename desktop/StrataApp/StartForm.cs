// The start dialog: which load profile (with its summary), on which port; start with the window, or the server only.
namespace StrataApp;

internal sealed class StartForm : Form
{
    public string? ProfileName { get; private set; }
    public int Port { get; private set; }
    public bool Headless { get; private set; }
    public bool HeadlessOnly { get; }
    private readonly ComboBox list = new() { DropDownStyle = ComboBoxStyle.DropDownList, Dock = DockStyle.Top, Font = new Font("Segoe UI", 11f), Height = 36 };
    private readonly NumericUpDown port = new() { Minimum = 1, Maximum = 65535, Value = 7232, Dock = DockStyle.Top, Font = new Font("Segoe UI", 11f) };
    private List<Profile> profiles = new();

    public StartForm(ServerHost host, string? wanted, int? portOverride, bool headlessOnly = false)
    {
        HeadlessOnly = headlessOnly;
        Text = "Strata - avvio";
        FormBorderStyle = FormBorderStyle.FixedDialog; MaximizeBox = false; MinimizeBox = false;
        StartPosition = FormStartPosition.CenterParent;
        ClientSize = new Size(840, 340);
        AutoScaleMode = AutoScaleMode.Dpi;
        Font = new Font("Segoe UI", 10.5f);
        var pad = new Panel { Dock = DockStyle.Fill, Padding = new Padding(24, 20, 24, 16) };
        var lp = new Label { Text = "Profilo di carico", Dock = DockStyle.Top, Height = 26 };
        var hint = new Label { Text = "I profili si creano e si scelgono come predefiniti nel Loader (Carica modello).", Dock = DockStyle.Top, Height = 44, ForeColor = Color.FromArgb(90, 90, 90) };
        var lport = new Label { Text = "Porta", Dock = DockStyle.Top, Height = 26 };
        var buttons = new FlowLayoutPanel { Dock = DockStyle.Bottom, Height = 60, FlowDirection = FlowDirection.RightToLeft };
        var ok = new Button { Text = HeadlessOnly ? "Avvia solo server" : "Avvia", AutoSize = true, MinimumSize = new Size(150, 40), DialogResult = DialogResult.OK };
        var headless = new Button { Text = "Avvia solo server", AutoSize = true, MinimumSize = new Size(200, 40) };
        var cancel = new Button { Text = "Esci", AutoSize = true, MinimumSize = new Size(100, 40), DialogResult = DialogResult.Cancel };
        buttons.Controls.Add(ok);
        if (!HeadlessOnly) buttons.Controls.Add(headless);
        buttons.Controls.Add(cancel);
        pad.Controls.Add(port); pad.Controls.Add(lport); pad.Controls.Add(new Panel { Dock = DockStyle.Top, Height = 8 });
        pad.Controls.Add(hint); pad.Controls.Add(list); pad.Controls.Add(lp);
        pad.Controls.Add(buttons);
        Controls.Add(pad);
        AcceptButton = ok; CancelButton = cancel;
        headless.Click += (_, _) => { Headless = true; Finish(); DialogResult = DialogResult.OK; };
        ok.Click += (_, _) => { Headless = HeadlessOnly; Finish(); };
        list.SelectedIndexChanged += (_, _) => { if (list.SelectedIndex >= 0 && portOverride == null) port.Value = profiles[list.SelectedIndex].Port; };
        Load += (_, _) =>
        {
            string def = "builtin:safe";
            try { (profiles, def) = host.Profiles(); }
            catch (Exception e) { profiles = new() { new Profile("builtin:safe", "Valori sicuri", 7232, "", true) }; hint.Text = "Profili non letti: " + e.Message; }
            foreach (var p in profiles)
                list.Items.Add($"{p.Name}{(p.Id == def ? "  ★ predefinito" : "")}{(p.Summary.Length > 0 ? "  —  " + p.Summary : "")}");
            int i = profiles.FindIndex(p => wanted != null ? string.Equals(p.Name, wanted, StringComparison.OrdinalIgnoreCase) : p.Id == def);
            list.SelectedIndex = Math.Max(0, i);
            if (portOverride != null) port.Value = portOverride.Value;
        };
    }

    private void Finish()
    {
        ProfileName = profiles.Count > 0 ? profiles[Math.Max(0, list.SelectedIndex)].Name : "Valori sicuri";
        Port = (int)port.Value;
    }
}
