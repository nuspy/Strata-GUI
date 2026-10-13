// StrataGUI.exe - Strata GUI, the main interface of this fork of Strata, in its own window. One instance: a second start brings the first one's window back.
namespace StrataApp;

internal sealed class Options
{
    public int? Port;                 // --porta / --port N (tests and a second server): else the profile's port
    public bool Mock;                 // --mock: the mock engine on --porta, started directly (no script, no model)
    public string? Profile;           // --profilo / --config "nome": else the default profile
    public string? Model;             // --model "<shard 1 or name>": else the profile's / the default server model
    public double? VramGb;            // --vram-libera GB: else the profile's
    public bool Now;                  // --subito: load the model at once and open the chat (no Loader first)
    public bool Quit;                 // --spegni: tell the running StrataGUI.exe to switch Strata off (Spegni), then exit
    public string? Root;              // --root DIR: the Strata folder (else found upward from the exe)
    public string BaseConfig = "strata-orca-iq3_xxs.json";   // optional: without it the chosen model's settings write one
    public bool DialogOnly;
    public bool MigrateOnly;
    public string? Lang;              // --lang it|en: else STRATA_LANG, the per-user setting, English

    public static Options Parse(string[] args)
    {
        var o = new Options();
        for (int i = 0; i < args.Length; i++)
        {
            string a = args[i].ToLowerInvariant();
            if (a.Length > 1 && a[0] == '-' && a[1] != '-') a = "-" + a;   // one dash or two, as the scripts
            string? next = i + 1 < args.Length ? args[i + 1] : null;
            switch (a)
            {
                case "--porta": case "--port": if (int.TryParse(next, out int p) && p is > 0 and < 65536) o.Port = p; i++; break;
                case "--mock": o.Mock = true; break;
                case "--profilo": case "--config": o.Profile = next; i++; break;
                case "--model": case "--modello": o.Model = next; i++; break;
                case "--lang": o.Lang = next; i++; break;
                case "--vram-libera": case "--vram-free":
                    if (double.TryParse(next?.Replace(',', '.'), System.Globalization.NumberStyles.Float,
                                        System.Globalization.CultureInfo.InvariantCulture, out double g) && g >= 0) o.VramGb = g;
                    i++; break;
                case "--subito": o.Now = true; break;
                case "--spegni": o.Quit = true; break;
                case "--root": o.Root = next; i++; break;
                case "--base": if (next != null) o.BaseConfig = next; i++; break;
                // tests: the per-user Loader files (models folder, profiles) in another folder; the CLI and the
                // scripts this app starts inherit it
                case "--dati": if (next != null) Environment.SetEnvironmentVariable("STRATA_LOADER_DATA", Path.GetFullPath(next)); i++; break;
                case "--solo-dialogo": o.DialogOnly = true; break;   // tests: show the start dialog, then exit
                case "--solo-migrazione": o.MigrateOnly = true; break;   // tests: copy the old app-state.json over, then exit
            }
        }
        return o;
    }

    public string InstanceName => DialogOnly ? "Local\\StrataGUI.dialog" : Mock ? $"Local\\StrataGUI.mock.{Port}" : "Local\\StrataGUI";
}

internal static class Program
{
    [STAThread]
    private static int Main(string[] args)
    {
        var opts = Options.Parse(args);
        L.Init(opts.Lang);
        if (opts.MigrateOnly) { AppState.Migrate(); return File.Exists(AppState.PathName) ? 0 : 1; }
        using var mutex = new Mutex(true, opts.InstanceName, out bool first);
        if (!first)
        {
            try { EventWaitHandle.OpenExisting(opts.InstanceName + (opts.Quit ? ".quit" : ".show")).Set(); } catch { /* it is closing */ }
            return 0;
        }
        if (opts.Quit) return 0;                          // nothing runs: nothing to switch off
        using var show = new EventWaitHandle(false, EventResetMode.AutoReset, opts.InstanceName + ".show");
        using var quit = new EventWaitHandle(false, EventResetMode.AutoReset, opts.InstanceName + ".quit");
        ApplicationConfiguration.Initialize();
        string? root = ServerHost.FindRoot(opts.Root);
        if (root == null)
        {
            MessageBox.Show(L.T("Non trovo la cartella di Strata (quella con Avvia-Strata.ps1). Avvia StrataGUI.exe dalla sua " +
                                "cartella dist dentro Strata, oppure con --root \"cartella\".",
                                "The Strata folder (the one with Avvia-Strata.ps1) is not found. Start StrataGUI.exe from its dist " +
                                "folder inside Strata, or with --root \"folder\"."), "Strata GUI",
                            MessageBoxButtons.OK, MessageBoxIcon.Error);
            return 1;
        }
        if (opts.DialogOnly)
        {
            using var dlg = new StartForm(new ServerHost(root, opts), opts.Profile, opts.Port, AppState.LastModel());
            dlg.StartPosition = FormStartPosition.CenterScreen;
            Application.Run(dlg);
            return 0;
        }
        Application.Run(new MainForm(opts, new ServerHost(root, opts), show, quit));
        GC.KeepAlive(mutex);
        return 0;
    }
}
