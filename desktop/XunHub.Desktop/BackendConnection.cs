using System.Diagnostics;
using System.IO;
using System.Net;
using System.Net.Http;
using System.Net.NetworkInformation;
using System.Text.Json;

namespace XunHub.Desktop;

internal sealed class BackendConnectionException(string message) : Exception(message);

internal sealed class BackendConnection(DesktopOptions options) : IDisposable
{
    private readonly Uri overview = new($"http://127.0.0.1:{options.Port}/");
    private readonly HttpClient http = new(new HttpClientHandler { UseProxy = false, AllowAutoRedirect = false })
    {
        Timeout = TimeSpan.FromSeconds(1),
        MaxResponseContentBufferSize = 2048,
    };

    public async Task<Uri> ConnectAsync(CancellationToken cancellationToken)
    {
        if (HasLocalListener() && await IsReadyAsync(cancellationToken))
            return overview;
        if (options.WindowOnly)
            throw new BackendConnectionException("XunHub 后台已停止。请重新打开桌面程序。");

        return await StartAndWaitAsync(cancellationToken);
    }

    private async Task<Uri> StartAndWaitAsync(CancellationToken cancellationToken)
    {
        using Process backend = Start();
        var elapsed = Stopwatch.StartNew();
        while (elapsed.Elapsed < TimeSpan.FromSeconds(20))
        {
            if (await IsReadyAsync(cancellationToken, starting: true))
                return overview;
            if (backend.HasExited)
                break;
            await Task.Delay(TimeSpan.FromMilliseconds(250), cancellationToken);
        }

        throw new BackendConnectionException("XunHub 后台未能启动。请检查数据目录中的 desktop-runtime.log 后重试。");
    }

    public async Task<Uri> ReloadAsync(CancellationToken cancellationToken)
    {
        if (HasLocalListener())
        {
            if (!await IsReadyAsync(cancellationToken))
                throw new BackendConnectionException("本机端口已被其他程序占用，暂时无法重新连接。");
            File.WriteAllText(Path.Combine(options.DataDirectory, "runtime.reload"), string.Empty);
            var elapsed = Stopwatch.StartNew();
            while (elapsed.Elapsed < TimeSpan.FromSeconds(12))
            {
                if (!HasLocalListener() && RuntimeLockReleased())
                    break;
                await Task.Delay(150, cancellationToken);
            }
            if (HasLocalListener() || !RuntimeLockReleased())
                throw new BackendConnectionException("接入设置已经保存，但后台还在重启。请稍后重试。");
        }

        return await StartAndWaitAsync(cancellationToken);
    }

    public async Task StopConfiguredInstanceAsync()
    {
        if (!HasLocalListener())
            return;
        try
        {
            if (!await IsReadyAsync(CancellationToken.None))
                return;
        }
        catch (BackendConnectionException)
        {
            // Never send a shutdown request to an unverified listener.
            return;
        }

        File.WriteAllText(Path.Combine(options.DataDirectory, "runtime.stop"), string.Empty);
        var elapsed = Stopwatch.StartNew();
        while (elapsed.Elapsed < TimeSpan.FromSeconds(12))
        {
            if (!HasLocalListener() && RuntimeLockReleased())
                return;
            await Task.Delay(150);
        }
        throw new BackendConnectionException("设置已经保存。后台还在退出，请稍后重新打开 XunHub。");
    }

    private bool RuntimeLockReleased()
    {
        try
        {
            using var file = new FileStream(Path.Combine(options.DataDirectory, "runtime.lock"),
                                            FileMode.Open, FileAccess.ReadWrite, FileShare.ReadWrite);
            file.Lock(0, 1);
            file.Unlock(0, 1);
            return true;
        }
        catch (FileNotFoundException)
        {
            return true;
        }
        catch (IOException)
        {
            return false;
        }
    }

    public bool? ReadModelEnabledOverride() => RunSetupModelCommand("read") switch
    {
        "true" => true,
        "false" => false,
        _ => null,
    };

    public void ResetModelEnabledOverride() => RunSetupModelCommand("reset");

    private string RunSetupModelCommand(string mode)
    {
        if (!File.Exists(Path.Combine(options.DataDirectory, "xunhub.sqlite3")))
            return "";

        var launch = PythonLaunch();
        launch.RedirectStandardOutput = true;
        foreach (string argument in new[] { "-m", "xunhub.runtime", "--data-dir", options.DataDirectory,
                                            "--setup-model-state", mode })
            launch.ArgumentList.Add(argument);
        using var process = Process.Start(launch)
            ?? throw new BackendConnectionException("无法读取或应用本地模型设置。");
        if (!process.WaitForExit(10_000))
        {
            process.Kill();
            throw new BackendConnectionException("本地模型设置没有及时响应，请重新打开设置向导。");
        }
        if (process.ExitCode != 0)
            throw new BackendConnectionException("无法读取或应用本地模型设置。");
        return process.StandardOutput.ReadToEnd().Trim();
    }

    private bool HasLocalListener()
    {
        // Windows may retry a connection to an unused port longer than the HTTP probe timeout.
        return IPGlobalProperties.GetIPGlobalProperties().GetActiveTcpListeners().Any(endpoint =>
            endpoint.Port == options.Port && (IPAddress.IsLoopback(endpoint.Address)
                || endpoint.Address.Equals(IPAddress.Any) || endpoint.Address.Equals(IPAddress.IPv6Any)));
    }

    private async Task<bool> IsReadyAsync(CancellationToken cancellationToken, bool starting = false)
    {
        try
        {
            using var response = await http.GetAsync(new Uri(overview, "api/desktop/identity"), cancellationToken);
            if (response.IsSuccessStatusCode)
            {
                using var body = JsonDocument.Parse(await response.Content.ReadAsStreamAsync(cancellationToken));
                if (body.RootElement.ValueKind == JsonValueKind.Object
                    && body.RootElement.TryGetProperty("app", out var app) && app.ValueKind == JsonValueKind.String
                    && app.GetString() == "xunhub-desktop"
                    && body.RootElement.TryGetProperty("instance", out var instance) && instance.ValueKind == JsonValueKind.String
                    && instance.GetString() == options.InstanceKey)
                    return true;
            }
        }
        catch (HttpRequestException error) when (error.HttpRequestError == HttpRequestError.ConnectionError)
        {
            return false;
        }
        catch (OperationCanceledException) when (!cancellationToken.IsCancellationRequested)
        {
            if (starting)
                return false;
            throw new BackendConnectionException($"本机端口 {options.Port} 没有及时响应。请检查后台后重试。");
        }
        catch (HttpRequestException)
        {
            // An unexpected service can return an invalid or oversized response.
        }
        catch (JsonException)
        {
            // A response without the expected identity must not be loaded.
        }

        throw new BackendConnectionException(
            $"本机端口 {options.Port} 已在使用。如果旧版 XunHub 正在运行，请先退出，再点击重试。");
    }

    private ProcessStartInfo PythonLaunch()
    {
        string python = Path.Combine(options.ProjectDirectory, ".venv", "Scripts", "python.exe");
        var launch = new ProcessStartInfo
        {
            FileName = options.IsPackaged ? options.BundledPythonPath : File.Exists(python) ? python : "python.exe",
            WorkingDirectory = options.ProjectDirectory,
            UseShellExecute = false,
            CreateNoWindow = true,
        };
        // Never let the interpreter or its `sys.executable -m ...` children write
        // bytecode caches into the install directory, which would break reinstalling.
        launch.Environment["PYTHONDONTWRITEBYTECODE"] = "1";
        return launch;
    }

    private Process Start()
    {
        var launch = PythonLaunch();
        string[] runtimeArguments =
        [
            "-m", "xunhub.runtime",
            "--port", options.Port.ToString(System.Globalization.CultureInfo.InvariantCulture),
            "--data-dir", options.DataDirectory,
            "--no-browser",
            "--desktop-window", Environment.ProcessPath!,
            "--desktop-log", Path.Combine(options.DataDirectory, "desktop-runtime.log"),
        ];
        foreach (string argument in runtimeArguments)
            launch.ArgumentList.Add(argument);
        if (options.IsPackaged || options.ConfigPath is not null)
        {
            launch.ArgumentList.Add("--config");
            launch.ArgumentList.Add(options.EffectiveConfigPath);
        }
        try
        {
            return Process.Start(launch) ?? throw new BackendConnectionException("无法启动 XunHub 后台。");
        }
        catch (System.ComponentModel.Win32Exception)
        {
            throw new BackendConnectionException("找不到可用的 Python。请检查项目虚拟环境或系统中的 Python。");
        }
    }

    public void Dispose() => http.Dispose();
}
