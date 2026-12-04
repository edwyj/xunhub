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

    private Process Start()
    {
        string python = Path.Combine(options.ProjectDirectory, ".venv", "Scripts", "python.exe");
        var launch = new ProcessStartInfo
        {
            FileName = File.Exists(python) ? python : "python.exe",
            WorkingDirectory = options.ProjectDirectory,
            UseShellExecute = false,
            CreateNoWindow = true,
        };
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
        if (options.ConfigPath is not null)
        {
            launch.ArgumentList.Add("--config");
            launch.ArgumentList.Add(options.ConfigPath);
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
