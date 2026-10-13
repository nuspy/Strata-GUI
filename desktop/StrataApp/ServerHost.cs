// The server's side of StrataGUI.exe: the Strata folder, the profiles and running servers (python -m serve.loader_cli),
// the start (Avvia-Strata.ps1 -perApp bound to a kill-on-close Job Object: the web server without the model, or the mock
// engine for tests), the load, and the stop.
using System.ComponentModel;
using System.Diagnostics;
using System.Net.Http;
using System.Runtime.InteropServices;
using System.Text;
using System.Text.Json;

namespace StrataApp;

internal sealed record Profile(string Id, string Name, int Port, string Summary, bool Builtin, string Model = "", int? VramReserveMib = null);
internal sealed record ModelInfo(string Id, string Name, string Status, string Reason, string Quant, double SizeGb, string Publisher, bool Current)
{
    public string StatusText => Status switch { "ready" => L.T("Pronto", "Ready"), "prepare" => L.T("Da preparare", "To prepare"),
                                                _ => L.T("Non compatibile", "Not compatible") };
    public override string ToString() => $"[{StatusText}]  {Name}  —  {(Publisher.Length > 0 ? Publisher + " · " : "")}{Quant} · {SizeGb:0.#} GB";
}
internal sealed record ModelsState(string? Dir, bool DirSet, bool DirOk, string? DirError, List<string> Suggestions, List<ModelInfo> Models, string? DefaultModel);
internal sealed record RunningServer(int Port, int? Pid, string? Profile, string? Model, bool Loaded, string Url);

internal sealed class ServerHost : IDisposable
{
    public string Root { get; }
    public string Python => Path.Combine(Root, ".venv", "Scripts", "python.exe");
    public string BaseConfig => Path.Combine(Root, opts.BaseConfig);
    public Process? Proc { get; private set; }            // the script (or the mock server) this window started
    public int Port { get; private set; }
    public string? ProfileName { get; private set; }
    public bool Owned => Proc != null;                   // started here (else attached to a running server)
    private readonly Options opts;
    private JobObject? job;
    private static readonly HttpClient Http = new() { Timeout = TimeSpan.FromSeconds(5) };

    public ServerHost(string root, Options opts) { Root = root; this.opts = opts; }

    public static string? FindRoot(string? given)
    {
        if (given != null) return File.Exists(Path.Combine(given, "Avvia-Strata.ps1")) ? Path.GetFullPath(given) : null;
        for (var d = new DirectoryInfo(AppContext.BaseDirectory); d != null; d = d.Parent)
            if (File.Exists(Path.Combine(d.FullName, "Avvia-Strata.ps1"))) return d.FullName;
        return null;
    }

    // ------------------------------------------------------------------ python -m serve.loader_cli
    private (int code, JsonElement json) Cli(params string[] args)
    {
        var psi = new ProcessStartInfo(Python) { WorkingDirectory = Root, UseShellExecute = false, CreateNoWindow = true,
                                                 RedirectStandardOutput = true, RedirectStandardError = true,
                                                 StandardOutputEncoding = Encoding.UTF8 };
        psi.ArgumentList.Add("-m"); psi.ArgumentList.Add("serve.loader_cli");
        foreach (var a in args) psi.ArgumentList.Add(a);
        psi.Environment["PYTHONIOENCODING"] = "utf-8";
        using var p = Process.Start(psi)!;
        string outText = p.StandardOutput.ReadToEnd();
        p.WaitForExit(60000);
        string last = outText.Split('\n', StringSplitOptions.RemoveEmptyEntries).LastOrDefault() ?? "{}";
        using var doc = JsonDocument.Parse(last);
        return (p.ExitCode, doc.RootElement.Clone());
    }

    private static string? Str(JsonElement e, string name) =>
        e.TryGetProperty(name, out var v) && v.ValueKind == JsonValueKind.String ? v.GetString() : null;

    /// A message of serve/loader_cli.py in the app's language: "<name>_it" in Italian, "<name>" in English.
    private static string? Msg(JsonElement e, string name) => L.Code == "it" ? Str(e, name + "_it") ?? Str(e, name) : Str(e, name) ?? Str(e, name + "_it");

    public (List<Profile> items, string defaultId) Profiles()
    {
        var (_, j) = Cli("profiles", "--base", BaseConfig);
        var list = new List<Profile>();
        foreach (var x in j.GetProperty("items").EnumerateArray())
            list.Add(new Profile(x.GetProperty("id").GetString()!, x.GetProperty("name").GetString()!,
                                 x.TryGetProperty("port", out var pt) && pt.ValueKind == JsonValueKind.Number ? pt.GetInt32() : 7232,
                                 Str(x, "summary") ?? "",
                                 x.TryGetProperty("builtin", out var b) && b.GetBoolean(),
                                 Str(x, "model") ?? "",
                                 x.TryGetProperty("vram_reserve_mib", out var vr) && vr.ValueKind == JsonValueKind.Number ? vr.GetInt32() : null));
        return (list, j.GetProperty("default").GetString() ?? "builtin:safe");
    }

    // ------------------------------------------------------------------ the models folder (serve/models.py)
    public ModelsState Models(bool rescan = false)
    {
        var args = new List<string> { "models", "--base", BaseConfig };
        if (rescan) args.Add("--rescan");
        var (_, j) = Cli(args.ToArray());
        var models = new List<ModelInfo>();
        foreach (var m in j.GetProperty("models").EnumerateArray())
        {
            string reason = m.TryGetProperty("reason", out var r) && r.ValueKind == JsonValueKind.Object ? Str(r, L.Code) ?? Str(r, "en") ?? "" : "";
            models.Add(new ModelInfo(Str(m, "id")!, Str(m, "name") ?? "", Str(m, "status") ?? "incompatible", reason,
                                     Str(m, "quant") ?? "", m.TryGetProperty("size_gb", out var g) && g.ValueKind == JsonValueKind.Number ? g.GetDouble() : 0,
                                     Str(m, "publisher") ?? "", m.TryGetProperty("current", out var c) && c.ValueKind == JsonValueKind.True));
        }
        var sugg = new List<string>();
        if (j.TryGetProperty("suggestions", out var ss) && ss.ValueKind == JsonValueKind.Array)
            foreach (var s in ss.EnumerateArray()) if (Str(s, "path") is { } p) sugg.Add(p);
        string? dirErr = j.TryGetProperty("dir_error", out var de) && de.ValueKind == JsonValueKind.Object ? Str(de, L.Code) ?? Str(de, "en") : null;
        var (_, d) = Cli("default-model");
        return new ModelsState(Str(j, "dir"), j.TryGetProperty("dir_set", out var ds) && ds.ValueKind == JsonValueKind.True,
                               j.TryGetProperty("dir_ok", out var dk) && dk.ValueKind == JsonValueKind.True, dirErr, sugg, models,
                               Str(d, "model"));
    }

    /// The models folder: checked (exists, readable) and saved per user; null when fine, else why (Italian).
    public string? SetModelsDir(string path)
    {
        var (code, j) = Cli("models-dir", "--set", path);
        return code == 0 ? null : Msg(j, "error") ?? L.T($"cartella non accettata (codice {code})", $"folder not accepted (code {code})");
    }

    public string? SetDefaultModel(string id)
    {
        var (code, j) = Cli("default-model", "--set", id);
        return code == 0 ? null : Msg(j, "error") ?? L.T($"non impostato (codice {code})", $"not set (code {code})");
    }

    public List<RunningServer> Running(int extraPort)
    {
        var (_, j) = Cli("running", "--ports", extraPort.ToString());
        var list = new List<RunningServer>();
        foreach (var s in j.GetProperty("servers").EnumerateArray())
        {
            if (!s.GetProperty("answers").GetBoolean()) continue;
            list.Add(new RunningServer(s.GetProperty("port").GetInt32(),
                                       s.GetProperty("pid").ValueKind == JsonValueKind.Number ? s.GetProperty("pid").GetInt32() : null,
                                       s.GetProperty("profile").ValueKind == JsonValueKind.String ? s.GetProperty("profile").GetString() : null,
                                       s.GetProperty("model").ValueKind == JsonValueKind.String ? s.GetProperty("model").GetString() : null,
                                       s.GetProperty("loaded").ValueKind == JsonValueKind.True,
                                       s.GetProperty("url").GetString()!));
        }
        return list;
    }

    /// The profile checked like the Loader (form, VRAM / RAM / commit): null when it fits, else the Italian reasons.
    public string? Check(string profile, int port, string? model = null, double? vramGb = null)
    {
        var args = new List<string> { "resolve", "--base", BaseConfig, "--profile", profile, "--port", port.ToString(), "--check-only" };
        if (!string.IsNullOrEmpty(model)) { args.Add("--model"); args.Add(model); }
        if (vramGb is double g) { args.Add("--vram-reserve-mib"); args.Add(((int)Math.Round(g * 1024)).ToString()); }
        var (code, j) = Cli(args.ToArray());
        if (code == 0) return null;
        if (j.TryGetProperty(L.Code == "it" ? "problems_it" : "problems", out var pr) && pr.GetArrayLength() > 0)
            return string.Join("\n\n", pr.EnumerateArray().Select(x => "• " + x.GetString()));
        return Msg(j, "error") ?? L.T($"controllo non riuscito (codice {code})", $"check failed (code {code})");
    }

    // ------------------------------------------------------------------ start
    private static string PowerShell()
    {
        foreach (var dir in (Environment.GetEnvironmentVariable("PATH") ?? "").Split(';'))
        {
            try { if (File.Exists(Path.Combine(dir.Trim(), "pwsh.exe"))) return Path.Combine(dir.Trim(), "pwsh.exe"); } catch { }
        }
        return "powershell.exe";
    }

    private static IEnumerable<string> ModelArgs(string? model, double? vramGb)
    {
        if (!string.IsNullOrEmpty(model)) { yield return "--model"; yield return model; }
        if (vramGb is double g) { yield return "--vram-libera"; yield return g.ToString(System.Globalization.CultureInfo.InvariantCulture); }
    }

    // the address the server answers on, from its first lines: the script's "server web attivo ... su <url>", the
    // server's own "ready: <url>v1"
    private static readonly System.Text.RegularExpressions.Regex ReadyLine =
        new(@"(?:server web attivo|ready:).*?http://127\.0\.0\.1:(\d+)/", System.Text.RegularExpressions.RegexOptions.IgnoreCase);

    /// The web server for this window, WITHOUT the model (the Loader loads it): Avvia-Strata.ps1 -perApp (the profile,
    /// port, model and VRAM to leave free when given; else the defaults), bound to this window's Job Object (closing
    /// the job ends the script, the server and the engine); every line it prints goes to onLine.  --mock: the mock
    /// engine started directly (tests).  Port is known once the server says where it listens.
    public void Start(string? profile, int? port, string? model, double? vramGb, Action<string> onLine, Action<int> onExit)
    {
        Port = port ?? 0; ProfileName = profile;
        job ??= new JobObject();
        ProcessStartInfo psi;
        if (opts.Mock)
        {
            psi = new ProcessStartInfo(Python);
            foreach (var a in new[] { "-m", "serve.server", "--engine", "mock", "--config", BaseConfig, "--port", (port ?? 7298).ToString(), "--lazy" })
                psi.ArgumentList.Add(a);
            psi.Environment["PYTHONIOENCODING"] = "utf-8";
        }
        else
        {
            psi = new ProcessStartInfo(PowerShell());
            var args = new List<string> { "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", Path.Combine(Root, "Avvia-Strata.ps1"), "-perApp", "--lang", L.Code };
            if (!string.IsNullOrEmpty(profile)) { args.Add("--config"); args.Add(profile); }
            if (port is int pt) { args.Add("--port"); args.Add(pt.ToString()); }
            args.AddRange(ModelArgs(model, vramGb));
            foreach (var a in args) psi.ArgumentList.Add(a);
        }
        psi.WorkingDirectory = Root; psi.UseShellExecute = false; psi.CreateNoWindow = true;
        psi.RedirectStandardOutput = true; psi.RedirectStandardError = true;
        psi.StandardOutputEncoding = Encoding.UTF8; psi.StandardErrorEncoding = Encoding.UTF8;
        var p = new Process { StartInfo = psi, EnableRaisingEvents = true };
        void Seen(string line)
        {
            var m = ReadyLine.Match(line);
            if (m.Success && Port == 0 && int.TryParse(m.Groups[1].Value, out int n)) Port = n;
            onLine(line);
        }
        p.OutputDataReceived += (_, e) => { if (e.Data != null) Seen(e.Data); };
        p.ErrorDataReceived += (_, e) => { if (e.Data != null) Seen(e.Data); };
        p.Exited += (_, _) => onExit(SafeExitCode(p));
        p.Start();
        job.Assign(p);                                    // before the server and the engine exist: they inherit it
        p.BeginOutputReadLine(); p.BeginErrorReadLine();
        Proc = p;
    }

    private static int SafeExitCode(Process p) { try { return p.ExitCode; } catch { return -1; } }

    /// --subito: load the model now (POST /load, what the Loader's "Carica" does without changes); true when loaded.
    public async Task<bool> LoadNow()
    {
        try
        {
            using var body = new StringContent("{}", Encoding.UTF8, "application/json");
            using var http = new HttpClient { Timeout = TimeSpan.FromMinutes(30) };
            using var r = await http.PostAsync($"http://127.0.0.1:{Port}/load", body);
            return r.IsSuccessStatusCode;
        }
        catch { return false; }
    }

    /// "Avvia solo server": the script in the background (-server), no window, no tray icon; not bound to this app.
    public void StartHeadless(string profile, int port, string? model = null, double? vramGb = null)
    {
        var psi = new ProcessStartInfo(PowerShell()) { WorkingDirectory = Root, UseShellExecute = false, CreateNoWindow = true };
        foreach (var a in new[] { "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", Path.Combine(Root, "Avvia-Strata.ps1"),
                                  "-server", "--config", profile, "--port", port.ToString(), "--lang", L.Code }.Concat(ModelArgs(model, vramGb)))
            psi.ArgumentList.Add(a);
        Process.Start(psi);
    }

    public void Attach(RunningServer s) { Port = s.Port; ProfileName = s.Profile; }

    public async Task<(bool up, bool loaded)> Health()
    {
        try
        {
            using var r = await Http.GetAsync($"http://127.0.0.1:{Port}/health");
            using var doc = JsonDocument.Parse(await r.Content.ReadAsStringAsync());
            var root = doc.RootElement;
            return (root.TryGetProperty("service", out var s) && s.GetString() == "strata",
                    root.TryGetProperty("loaded", out var l) && l.ValueKind == JsonValueKind.True);
        }
        catch { return (false, false); }
    }

    // ------------------------------------------------------------------ stop
    /// Unload the model (the engine exits and frees its memory), then end what this window started (the job), or
    /// for a server started elsewhere Ferma-Strata.ps1 --port.  Returns the RAM available before and after (GiB).
    public async Task<(double before, double after)> Stop()
    {
        double before = Memory.AvailableGiB();
        try
        {
            using var cts = new CancellationTokenSource(TimeSpan.FromSeconds(180));
            using var body = new StringContent("{}", Encoding.UTF8, "application/json");
            await new HttpClient { Timeout = TimeSpan.FromSeconds(180) }.PostAsync($"http://127.0.0.1:{Port}/unload", body, cts.Token);
        }
        catch { /* not answering: ended below anyway */ }
        if (Owned)
        {
            job?.Dispose();                               // kill-on-close: the script, the server and the engine
            job = null;
            try { Proc!.WaitForExit(15000); } catch { }
        }
        else
        {
            var psi = new ProcessStartInfo(PowerShell()) { WorkingDirectory = Root, UseShellExecute = false, CreateNoWindow = true };
            foreach (var a in new[] { "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", Path.Combine(Root, "Ferma-Strata.ps1"),
                                      "--port", Port.ToString(), "--lang", L.Code })
                psi.ArgumentList.Add(a);
            using var p = Process.Start(psi)!;
            await p.WaitForExitAsync();
        }
        for (int i = 0; i < 20 && (await Health()).up; i++) await Task.Delay(500);
        await Task.Delay(3000);                           // pinned memory comes back shortly after the exit
        return (before, Memory.AvailableGiB());
    }

    public void Dispose() { job?.Dispose(); }
}

internal static class Memory
{
    [StructLayout(LayoutKind.Sequential)]
    private struct MEMORYSTATUSEX
    {
        public uint dwLength, dwMemoryLoad;
        public ulong ullTotalPhys, ullAvailPhys, ullTotalPageFile, ullAvailPageFile, ullTotalVirtual, ullAvailVirtual, ullAvailExtendedVirtual;
    }
    [DllImport("kernel32.dll", SetLastError = true)] private static extern bool GlobalMemoryStatusEx(ref MEMORYSTATUSEX m);
    public static double AvailableGiB()
    {
        var m = new MEMORYSTATUSEX { dwLength = (uint)Marshal.SizeOf<MEMORYSTATUSEX>() };
        return GlobalMemoryStatusEx(ref m) ? m.ullAvailPhys / (double)(1UL << 30) : 0;
    }
}

/// A Job Object with JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE: when its last handle closes (Spegni, or this app ending in
/// any way, crash included) Windows ends every process in it - the script, the server, the engine.
internal sealed class JobObject : IDisposable
{
    [StructLayout(LayoutKind.Sequential)]
    private struct BASIC { public long PerProcessUserTimeLimit, PerJobUserTimeLimit; public uint LimitFlags; public UIntPtr MinimumWorkingSetSize, MaximumWorkingSetSize; public uint ActiveProcessLimit; public UIntPtr Affinity; public uint PriorityClass, SchedulingClass; }
    [StructLayout(LayoutKind.Sequential)]
    private struct IOC { public ulong R, W, O, RT, WT, OT; }
    [StructLayout(LayoutKind.Sequential)]
    private struct EXT { public BASIC Basic; public IOC Io; public UIntPtr ProcessMemoryLimit, JobMemoryLimit, PeakProcessMemoryUsed, PeakJobMemoryUsed; }
    [DllImport("kernel32.dll", SetLastError = true, CharSet = CharSet.Unicode)] private static extern IntPtr CreateJobObject(IntPtr a, string? n);
    [DllImport("kernel32.dll", SetLastError = true)] private static extern bool SetInformationJobObject(IntPtr j, int c, ref EXT i, uint l);
    [DllImport("kernel32.dll", SetLastError = true)] private static extern bool AssignProcessToJobObject(IntPtr j, IntPtr p);
    [DllImport("kernel32.dll", SetLastError = true)] private static extern bool CloseHandle(IntPtr h);
    private IntPtr handle;

    public JobObject()
    {
        handle = CreateJobObject(IntPtr.Zero, null);
        if (handle == IntPtr.Zero) throw new Win32Exception(Marshal.GetLastWin32Error());
        var info = new EXT();
        info.Basic.LimitFlags = 0x2000;                   // JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        if (!SetInformationJobObject(handle, 9, ref info, (uint)Marshal.SizeOf<EXT>()))
            throw new Win32Exception(Marshal.GetLastWin32Error());
    }
    public void Assign(Process p)
    {
        if (!AssignProcessToJobObject(handle, p.Handle)) throw new Win32Exception(Marshal.GetLastWin32Error());
    }
    public void Dispose()
    {
        if (handle != IntPtr.Zero) { CloseHandle(handle); handle = IntPtr.Zero; }
    }
}
