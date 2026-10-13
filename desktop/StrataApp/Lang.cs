// The language of Strata GUI's own words (the window, the tray, the dialogs): English or Italian.
using System.Text.Json.Nodes;

namespace StrataApp;

/// --lang it|en, else STRATA_LANG, else the per-user setting "lang" (settings.json next to the profiles, chosen in the
/// web page's About > Settings), else English - never Windows' language (the owner's rule).  The scripts, the server
/// and the web page follow the same choice: the app passes it on as STRATA_LANG.
internal static class L
{
    public static string Code { get; private set; } = "en";

    public static void Init(string? arg)
    {
        Code = Pick(arg) ?? Pick(Environment.GetEnvironmentVariable("STRATA_LANG")) ?? Saved() ?? "en";
        Environment.SetEnvironmentVariable("STRATA_LANG", Code);
    }

    private static string? Pick(string? v) => v?.Trim().ToLowerInvariant() is "it" or "en" ? v.Trim().ToLowerInvariant() : null;

    private static string? Saved()
    {
        try { return Pick(JsonNode.Parse(File.ReadAllText(Path.Combine(AppState.DataDir, "settings.json")))?["lang"]?.GetValue<string>()); }
        catch { return null; }
    }

    /// The Italian or the English text.
    public static string T(string it, string en) => Code == "it" ? it : en;
}
