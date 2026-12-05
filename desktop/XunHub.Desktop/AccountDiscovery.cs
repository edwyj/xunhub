using System.Diagnostics;
using System.IO;
using System.Text;
using System.Text.Json;

namespace XunHub.Desktop;

internal sealed class AccountDiscoveryException(string code) : Exception(code)
{
    public string Code { get; } = code;
}

internal sealed record AccountCandidate(string Path, string Account);

internal sealed class AccountDiscovery(DesktopOptions options)
{
    private const int TimeoutMilliseconds = 20_000;

    public IReadOnlyList<AccountCandidate> Discover(string client)
    {
        string json = Run(client, null);
        return Parse(json, client);
    }

    public string Validate(string client, string path)
    {
        string json = Run(client, path);
        return ParseValidated(json, client, path);
    }

    private string Run(string client, string? path)
    {
        if (client is not ("qq" or "wechat"))
            throw new AccountDiscoveryException("account_discovery_client_invalid");

        var launch = PythonLaunch(client, path);
        using var process = Process.Start(launch)
            ?? throw new AccountDiscoveryException("account_discovery_start_failed");
        Task<string> output = process.StandardOutput.ReadToEndAsync();
        Task<string> diagnostics = process.StandardError.ReadToEndAsync();
        if (!process.WaitForExit(TimeoutMilliseconds))
        {
            try
            {
                process.Kill(entireProcessTree: true);
            }
            catch (Exception)
            {
                // The process may have exited between the wait and the kill.
            }
            throw new AccountDiscoveryException("account_discovery_timeout");
        }

        string json = output.GetAwaiter().GetResult();
        // Drain stderr so the child cannot block, but never surface its content.
        _ = diagnostics.GetAwaiter().GetResult();
        if (process.ExitCode != 0)
            throw new AccountDiscoveryException("account_discovery_failed");
        return json;
    }

    private ProcessStartInfo PythonLaunch(string client, string? path)
    {
        var launch = new ProcessStartInfo
        {
            FileName = PythonPath(),
            WorkingDirectory = options.ProjectDirectory,
            UseShellExecute = false,
            CreateNoWindow = true,
            RedirectStandardOutput = true,
            RedirectStandardError = true,
            StandardOutputEncoding = Encoding.UTF8,
            StandardErrorEncoding = Encoding.UTF8,
        };
        foreach (string argument in new[] { "-B", "-m", "xunhub.account_discovery", client, "--json" })
            launch.ArgumentList.Add(argument);
        if (path is not null)
        {
            launch.ArgumentList.Add("--path");
            launch.ArgumentList.Add(path);
        }
        launch.Environment["PYTHONDONTWRITEBYTECODE"] = "1";
        return launch;
    }

    private string PythonPath()
    {
        if (options.IsPackaged)
            return options.BundledPythonPath;
        string local = System.IO.Path.Combine(options.ProjectDirectory, ".venv", "Scripts", "python.exe");
        return File.Exists(local) ? local : "python.exe";
    }

    private static string ParseValidated(string json, string client, string requestedPath)
    {
        try
        {
            using var document = JsonDocument.Parse(json);
            JsonElement root = document.RootElement;
            if (root.ValueKind != JsonValueKind.Object
                || !root.TryGetProperty("client", out JsonElement reported) || reported.ValueKind != JsonValueKind.String
                || reported.GetString() != client
                || !root.TryGetProperty("path", out JsonElement path) || path.ValueKind != JsonValueKind.String
                || path.GetString() != requestedPath
                || !root.TryGetProperty("account", out JsonElement account) || account.ValueKind != JsonValueKind.String
                || string.IsNullOrEmpty(account.GetString()))
                throw new AccountDiscoveryException("account_discovery_output_invalid");
            return account.GetString()!;
        }
        catch (AccountDiscoveryException)
        {
            throw;
        }
        catch (JsonException)
        {
            throw new AccountDiscoveryException("account_discovery_output_invalid");
        }
    }

    private static IReadOnlyList<AccountCandidate> Parse(string json, string client)
    {
        try
        {
            using var document = JsonDocument.Parse(json);
            JsonElement root = document.RootElement;
            if (root.ValueKind != JsonValueKind.Object
                || !root.TryGetProperty("client", out JsonElement reported) || reported.ValueKind != JsonValueKind.String
                || reported.GetString() != client
                || !root.TryGetProperty("candidates", out JsonElement list) || list.ValueKind != JsonValueKind.Array)
                throw new AccountDiscoveryException("account_discovery_output_invalid");

            var candidates = new List<AccountCandidate>();
            foreach (JsonElement item in list.EnumerateArray())
            {
                if (item.ValueKind != JsonValueKind.Object
                    || !item.TryGetProperty("path", out JsonElement path) || path.ValueKind != JsonValueKind.String
                    || !item.TryGetProperty("account", out JsonElement account) || account.ValueKind != JsonValueKind.String)
                    throw new AccountDiscoveryException("account_discovery_output_invalid");
                string? pathText = path.GetString();
                string? accountText = account.GetString();
                if (string.IsNullOrEmpty(pathText) || string.IsNullOrEmpty(accountText))
                    throw new AccountDiscoveryException("account_discovery_output_invalid");
                candidates.Add(new AccountCandidate(pathText, accountText));
            }
            return candidates;
        }
        catch (AccountDiscoveryException)
        {
            throw;
        }
        catch (JsonException)
        {
            throw new AccountDiscoveryException("account_discovery_output_invalid");
        }
    }
}
