using System.ComponentModel;
using System.Diagnostics;
using System.Globalization;
using System.Reflection;
using System.Runtime.InteropServices;
using System.Text.Json;
using System.Text.Json.Nodes;
using Microsoft.Win32;
using Microsoft.Web.WebView2.Core;
using Microsoft.Web.WebView2.WinForms;

namespace XunHub.Desktop;

internal sealed class MainWindow : Form
{
    private const int WmSettingChange = 0x001A;
    private const int WmSystemColorChange = 0x0015;
    private const int WmThemeChanged = 0x031A;
    private const int WmSetIcon = 0x0080;
    private const int WmDpiChanged = 0x02E0;
    private const int IconSmall = 0;
    private const int IconBig = 1;
    private const int SmCxIcon = 11;
    private const int SmCyIcon = 12;
    private const int SmCxSmIcon = 49;
    private const int SmCySmIcon = 50;
    private const string DarkIconResource = "XunHub.Desktop.favicon-dark.ico";
    private const string LightIconResource = "XunHub.Desktop.favicon-light.ico";
    private const uint DwmUseImmersiveDarkMode = 20;
    private const uint RedrawInvalidate = 0x0001;
    private const uint RedrawFrame = 0x0400;

    private readonly DesktopOptions options;
    private readonly BackendConnection backend;
    private readonly AccountDiscovery discovery;
    private readonly bool openSourcesOnStart;
    private readonly CancellationTokenSource lifetime = new();
    private readonly TableLayoutPanel statusPanel;
    private readonly Label statusLabel;
    private readonly Button retryButton;
    private Icon? currentSmallIcon;
    private Icon? currentBigIcon;
    private (bool AppDark, bool SystemDark, int Dpi)? appliedIconTheme;
    private WebView2? webView;
    private Uri? overview;
    private ulong? initialNavigationId;
    private bool loading;
    private bool waitingForInitialNavigation;
    private bool pendingSourcesOpen;
    private readonly SemaphoreSlim accountChanges = new(1, 1);

    public MainWindow(DesktopOptions options, BackendConnection backend, bool openSourcesOnStart)
    {
        this.options = options;
        this.backend = backend;
        this.openSourcesOnStart = openSourcesOnStart;
        discovery = new AccountDiscovery(options);
        Text = "XunHub";
        var (_, initialSystemDark) = ReadThemePreference();
        currentBigIcon = LoadEmbeddedIcon(initialSystemDark ? DarkIconResource : LightIconResource, SystemInformation.IconSize);
        if (currentBigIcon is not null)
            Icon = currentBigIcon;
        var workArea = Screen.FromPoint(Cursor.Position).WorkingArea;
        ClientSize = new Size(Math.Min(1160, workArea.Width * 9 / 10), Math.Min(780, workArea.Height * 9 / 10));
        MinimumSize = new Size(480, 360);
        StartPosition = FormStartPosition.CenterScreen;

        statusLabel = new Label
        {
            Anchor = AnchorStyles.None,
            AutoSize = true,
            MaximumSize = new Size(360, 0),
            TextAlign = ContentAlignment.MiddleCenter,
            Text = "正在打开 XunHub…",
        };
        retryButton = new Button
        {
            Anchor = AnchorStyles.None,
            AutoSize = true,
            Margin = new Padding(3, 12, 3, 3),
            Text = "重试",
            Visible = false,
        };
        retryButton.Click += async (_, _) => await OpenOverviewAsync();

        statusPanel = new TableLayoutPanel
        {
            ColumnCount = 1,
            RowCount = 4,
            Dock = DockStyle.Fill,
            BackColor = SystemColors.Window,
            ForeColor = SystemColors.WindowText,
            Padding = new Padding(24),
        };
        statusPanel.ColumnStyles.Add(new ColumnStyle(SizeType.Percent, 100));
        statusPanel.RowStyles.Add(new RowStyle(SizeType.Percent, 50));
        statusPanel.RowStyles.Add(new RowStyle(SizeType.AutoSize));
        statusPanel.RowStyles.Add(new RowStyle(SizeType.AutoSize));
        statusPanel.RowStyles.Add(new RowStyle(SizeType.Percent, 50));
        statusPanel.Controls.Add(statusLabel, 0, 1);
        statusPanel.Controls.Add(retryButton, 0, 2);
        Controls.Add(statusPanel);
    }

    protected override void OnHandleCreated(EventArgs e)
    {
        base.OnHandleCreated(e);
        ApplyTitleBarTheme();
    }

    protected override void WndProc(ref Message m)
    {
        base.WndProc(ref m);
        if (IsHandleCreated && m.Msg is WmSettingChange or WmSystemColorChange or WmThemeChanged or WmDpiChanged)
            ApplyTitleBarTheme();
    }

    private static (bool AppDark, bool SystemDark) ReadThemePreference()
    {
        const string personalize = @"HKEY_CURRENT_USER\Software\Microsoft\Windows\CurrentVersion\Themes\Personalize";
        bool appDark = false;
        bool systemDark = false;
        try
        {
            if (!SystemInformation.HighContrast)
            {
                appDark = Registry.GetValue(personalize, "AppsUseLightTheme", null) is 0;
                object? systemLight = Registry.GetValue(personalize, "SystemUsesLightTheme", null);
                systemDark = systemLight is null ? appDark : systemLight is 0;
            }
        }
        catch (Exception error) when (error is System.Security.SecurityException or UnauthorizedAccessException or IOException)
        {
            // Leave the native frame in its default mode if theme settings cannot be read.
        }
        return (appDark, systemDark);
    }

    private void ApplyTitleBarTheme(bool forceIcons = false)
    {
        var (appDark, systemDark) = ReadThemePreference();
        int darkMode = appDark ? 1 : 0;
        if (DwmSetWindowAttribute(Handle, DwmUseImmersiveDarkMode, ref darkMode, sizeof(int)) >= 0 && Visible)
            RedrawWindow(Handle, IntPtr.Zero, IntPtr.Zero, RedrawInvalidate | RedrawFrame);
        ApplyWindowIcons(appDark, systemDark, forceIcons);
    }

    private void ApplyWindowIcons(bool appDark, bool systemDark, bool force = false)
    {
        int dpi = DeviceDpi > 0 ? DeviceDpi : 96;
        var nextState = (appDark, systemDark, dpi);
        if (appliedIconTheme == nextState && currentSmallIcon is not null && currentBigIcon is not null)
        {
            if (force)
            {
                SendMessageW(Handle, WmSetIcon, (IntPtr)IconBig, currentBigIcon.Handle);
                SendMessageW(Handle, WmSetIcon, (IntPtr)IconSmall, currentSmallIcon.Handle);
            }
            return;
        }

        Size smallSize = MetricIconSize(SmCxSmIcon, SmCySmIcon, dpi, SystemInformation.SmallIconSize);
        Size bigSize = MetricIconSize(SmCxIcon, SmCyIcon, dpi, SystemInformation.IconSize);

        Icon? newBig = LoadEmbeddedIcon(systemDark ? DarkIconResource : LightIconResource, bigSize);
        if (newBig is not null)
        {
            Icon? previousBig = currentBigIcon;
            currentBigIcon = newBig;
            Icon = newBig;
            SendMessageW(Handle, WmSetIcon, (IntPtr)IconBig, newBig.Handle);
            previousBig?.Dispose();
        }

        Icon? newSmall = LoadEmbeddedIcon(appDark ? DarkIconResource : LightIconResource, smallSize);
        if (newSmall is not null)
        {
            Icon? previousSmall = currentSmallIcon;
            currentSmallIcon = newSmall;
            SendMessageW(Handle, WmSetIcon, (IntPtr)IconSmall, newSmall.Handle);
            previousSmall?.Dispose();
        }

        appliedIconTheme = nextState;
    }

    private static Size MetricIconSize(int widthMetric, int heightMetric, int dpi, Size fallback)
    {
        try
        {
            int width = GetSystemMetricsForDpi(widthMetric, (uint)dpi);
            int height = GetSystemMetricsForDpi(heightMetric, (uint)dpi);
            if (width > 0 && height > 0)
                return new Size(width, height);
        }
        catch (EntryPointNotFoundException)
        {
            // Windows versions without GetSystemMetricsForDpi use system icon metrics.
        }
        return fallback;
    }

    private static Icon? LoadEmbeddedIcon(string resourceName, Size size)
    {
        using var stream = Assembly.GetExecutingAssembly().GetManifestResourceStream(resourceName);
        if (stream is null)
            return null;
        return new Icon(stream, size);
    }

    [DllImport("dwmapi.dll", ExactSpelling = true)]
    private static extern int DwmSetWindowAttribute(IntPtr window, uint attribute, ref int value, uint size);

    [DllImport("user32.dll", ExactSpelling = true)]
    [return: MarshalAs(UnmanagedType.Bool)]
    private static extern bool RedrawWindow(IntPtr window, IntPtr rectangle, IntPtr region, uint flags);

    [DllImport("user32.dll", ExactSpelling = true)]
    private static extern IntPtr SendMessageW(IntPtr window, int message, IntPtr wParam, IntPtr lParam);

    [DllImport("user32.dll", ExactSpelling = true)]
    private static extern int GetSystemMetricsForDpi(int index, uint dpi);

    protected override async void OnShown(EventArgs e)
    {
        base.OnShown(e);
        ApplyTitleBarTheme(forceIcons: true);
        await OpenOverviewAsync();
    }

    protected override void OnFormClosing(FormClosingEventArgs e)
    {
        base.OnFormClosing(e);
        if (!e.Cancel)
            lifetime.Cancel();
    }

    protected override void Dispose(bool disposing)
    {
        var disposingWindow = disposing && !IsDisposed;
        if (disposingWindow)
        {
            lifetime.Cancel();
            lifetime.Dispose();
        }
        base.Dispose(disposing);
        if (disposingWindow)
        {
            currentSmallIcon?.Dispose();
            currentSmallIcon = null;
            currentBigIcon?.Dispose();
            currentBigIcon = null;
        }
    }

    private async Task OpenOverviewAsync()
    {
        if (loading)
            return;

        var cancellationToken = lifetime.Token;
        loading = true;
        waitingForInitialNavigation = false;
        initialNavigationId = null;
        ShowStatus("正在打开 XunHub…");

        var errorMessage = "暂时连不上 XunHub，请稍后重试。";
        try
        {
            var address = await backend.ConnectAsync(cancellationToken);
            cancellationToken.ThrowIfCancellationRequested();
            if (openSourcesOnStart)
                address = new Uri(address, "?view=monitor");
            if (!address.IsAbsoluteUri || address.Scheme != Uri.UriSchemeHttp ||
                address.Host != "127.0.0.1" || address.Port <= 0 || address.UserInfo.Length != 0)
            {
                ShowStatus("XunHub 返回了无效的本机地址。", retry: true);
                return;
            }

            if (overview?.Port != address.Port)
                ResetWebView();
            overview = address;

            errorMessage = "桌面界面暂时无法加载，请重试。";
            if (webView is null)
                await CreateWebViewAsync(address, cancellationToken);
            cancellationToken.ThrowIfCancellationRequested();
            waitingForInitialNavigation = true;
            webView!.CoreWebView2.Navigate(address.AbsoluteUri);
        }
        catch (Exception) when (cancellationToken.IsCancellationRequested)
        {
        }
        catch (BackendConnectionException exception)
        {
            ResetWebView();
            ShowStatus(exception.Message, retry: true);
        }
        catch (WebView2RuntimeNotFoundException)
        {
            ResetWebView();
            ShowStatus("缺少 Microsoft Edge WebView2 Runtime。安装后可重试。", retry: true);
        }
        catch (Exception)
        {
            ResetWebView();
            ShowStatus(errorMessage, retry: true);
        }
        finally
        {
            loading = false;
        }
    }

    private async Task CreateWebViewAsync(Uri address, CancellationToken cancellationToken)
    {
        var profile = Path.Combine(
            Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData),
            "XunHub", "WebView2", address.Port.ToString(CultureInfo.InvariantCulture));
        var environment = await CoreWebView2Environment.CreateAsync(userDataFolder: profile);
        cancellationToken.ThrowIfCancellationRequested();

        var view = new WebView2 { Dock = DockStyle.Fill };
        webView = view;
        Controls.Add(view);
        statusPanel.BringToFront();
        await view.EnsureCoreWebView2Async(environment);
        cancellationToken.ThrowIfCancellationRequested();

        var core = view.CoreWebView2;
        core.Settings.AreHostObjectsAllowed = false;
        // Messages only flow between this host and the local XunHub page.
        core.Settings.IsWebMessageEnabled = true;
        core.Settings.AreDevToolsEnabled = false;
        core.Settings.IsStatusBarEnabled = false;
        core.NavigationStarting += OnNavigationStarting;
        core.FrameNavigationStarting += (_, args) => args.Cancel = !IsSameOrigin(args.Uri);
        core.NavigationCompleted += OnNavigationCompleted;
        core.WebMessageReceived += OnWebMessageReceived;
        core.NewWindowRequested += OnNewWindowRequested;
        core.LaunchingExternalUriScheme += (_, args) => args.Cancel = true;
        core.PermissionRequested += (_, args) => args.State = CoreWebView2PermissionState.Deny;
        core.ProcessFailed += OnWebViewProcessFailed;
    }

    private void OnNavigationStarting(object? sender, CoreWebView2NavigationStartingEventArgs e)
    {
        if (IsSameOrigin(e.Uri))
        {
            if (waitingForInitialNavigation && initialNavigationId is null)
                initialNavigationId = e.NavigationId;
            return;
        }

        e.Cancel = true;
        if (e.IsUserInitiated && !e.IsRedirected)
            OpenExternalLink(e.Uri);
    }

    private void OnNavigationCompleted(object? sender, CoreWebView2NavigationCompletedEventArgs e)
    {
        if (initialNavigationId != e.NavigationId)
            return;

        initialNavigationId = null;
        waitingForInitialNavigation = false;
        if (!e.IsSuccess || e.HttpStatusCode >= 400)
        {
            ShowStatus("XunHub 页面暂时无法加载，请重试。", retry: true);
            return;
        }

        statusPanel.Hide();
        webView?.Focus();
        if (pendingSourcesOpen)
            ShowSources();
    }

    public void ShowSources()
    {
        if (lifetime.IsCancellationRequested)
            return;
        if (webView?.CoreWebView2 is null || waitingForInitialNavigation)
        {
            pendingSourcesOpen = true;
            return;
        }

        pendingSourcesOpen = false;
        PostJson(new JsonObject { ["type"] = "xunhub:sources-open" });
    }

    private async void OnWebMessageReceived(object? sender, CoreWebView2WebMessageReceivedEventArgs e)
    {
        if (!IsSameOrigin(e.Source))
            return;

        JsonObject? message;
        try
        {
            message = JsonNode.Parse(e.WebMessageAsJson) as JsonObject;
        }
        catch (JsonException)
        {
            return;
        }
        if (message is null || StringValue(message, "type") != "xunhub:sources")
            return;

        string id = StringValue(message, "id");
        string command = StringValue(message, "command");
        string platform = StringValue(message, "platform");
        if (id.Length is 0 or > 64)
            return;
        switch (command)
        {
            case "state":
                ReplyState(id);
                break;
            case "discover":
                await DiscoverAsync(id, platform);
                break;
            case "choose":
                await ChooseFolderAsync(id, platform);
                break;
            case "save":
                await SaveAccountAsync(id, platform, StringValue(message, "path"));
                break;
            case "disconnect":
                await DisconnectAccountAsync(id, platform);
                break;
        }
    }

    private void ReplyState(string id)
    {
        try
        {
            Reply(id, "state", new JsonObject { ["ok"] = true, ["platforms"] = PlatformState() });
        }
        catch (Exception error) when (error is IOException or UnauthorizedAccessException or InvalidDataException)
        {
            Reply(id, "state", Failure("config_invalid", error.Message));
        }
    }

    private async Task DiscoverAsync(string id, string platform)
    {
        try
        {
            var candidates = await Task.Run(() => discovery.Discover(platform));
            var list = new JsonArray();
            foreach (AccountCandidate candidate in candidates)
                list.Add(new JsonObject { ["path"] = candidate.Path, ["account"] = candidate.Account });
            Reply(id, "discover", new JsonObject { ["ok"] = true, ["candidates"] = list });
        }
        catch (AccountDiscoveryException error)
        {
            Reply(id, "discover", Failure(error.Code, "暂时无法自动查找账号。"));
        }
        catch (Exception)
        {
            Reply(id, "discover", Failure("account_discovery_failed", "暂时无法自动查找账号。"));
        }
    }

    private async Task ChooseFolderAsync(string id, string platform)
    {
        if (platform is not ("qq" or "wechat"))
        {
            Reply(id, "choose", Failure("platform_invalid", "请选择要接入的消息平台。"));
            return;
        }

        using var dialog = new FolderBrowserDialog
        {
            Description = platform == "qq" ? "选择 QQ 账号文件夹" : "选择微信账号文件夹",
            UseDescriptionForTitle = true,
            ShowNewFolderButton = false,
        };
        if (dialog.ShowDialog(this) != DialogResult.OK)
        {
            Reply(id, "choose", Failure("cancelled", ""));
            return;
        }

        string path = dialog.SelectedPath;
        try
        {
            string account = await Task.Run(() => discovery.Validate(platform, path));
            Reply(id, "choose", new JsonObject { ["ok"] = true, ["path"] = path, ["account"] = account });
        }
        catch (AccountDiscoveryException error)
        {
            Reply(id, "choose", Failure(error.Code, "这个文件夹里没有找到对应的账号数据，请重新选择。"));
        }
        catch (Exception)
        {
            Reply(id, "choose", Failure("account_discovery_failed", "这个文件夹里没有找到对应的账号数据，请重新选择。"));
        }
    }

    private async Task SaveAccountAsync(string id, string platform, string path)
    {
        if (platform is not ("qq" or "wechat") || path.Length == 0)
        {
            Reply(id, "save", Failure("binding_invalid", "请先选择有效的账号文件夹。"));
            return;
        }

        await ChangeAccountAsync(id, "save", platform,
            () =>
            {
                discovery.Validate(platform, path);
                SetupConfiguration.SavePlatform(options, platform, path);
            },
            Path.GetFileName(Path.TrimEndingDirectorySeparator(path)),
            "接入设置没有生效，已恢复原来的账号。请稍后重试。");
    }

    private async Task DisconnectAccountAsync(string id, string platform)
    {
        if (platform is not ("qq" or "wechat"))
        {
            Reply(id, "disconnect", Failure("platform_invalid", "请选择要解除接入的消息平台。"));
            return;
        }

        await ChangeAccountAsync(id, "disconnect", platform,
            () => SetupConfiguration.DisablePlatform(options, platform),
            "",
            "解除没有生效，已恢复原来的接入。请稍后重试。");
    }

    // Account changes rewrite one shared config and restart the same backend.
    // Serialize the whole read, write, reload and rollback sequence so a save on
    // one platform cannot overwrite a save on the other or race its reload.
    private async Task ChangeAccountAsync(string id, string command, string platform,
        Action apply, string account, string reloadFailureMessage)
    {
        try
        {
            await accountChanges.WaitAsync(lifetime.Token);
        }
        catch (OperationCanceledException)
        {
            return;
        }

        try
        {
            string configPath = options.EffectiveConfigPath;
            string? previous;
            try
            {
                previous = File.Exists(configPath) ? File.ReadAllText(configPath) : null;
            }
            catch (Exception error) when (error is IOException or UnauthorizedAccessException)
            {
                Reply(id, command, Failure("config_invalid", "现有配置无法读取，请检查配置文件。"));
                return;
            }

            try
            {
                await Task.Run(apply);
            }
            catch (AccountDiscoveryException error)
            {
                Reply(id, command, Failure(error.Code, "账号文件夹已经变化，请重新选择。"));
                return;
            }
            catch (InvalidDataException error)
            {
                Reply(id, command, Failure("binding_invalid", error.Message));
                return;
            }
            catch (Exception error) when (error is IOException or UnauthorizedAccessException or JsonException)
            {
                Reply(id, command, Failure("save_failed", "无法保存接入设置，请确认目录仍可访问。"));
                return;
            }

            try
            {
                await backend.ReloadAsync(lifetime.Token);
            }
            catch (OperationCanceledException) when (lifetime.IsCancellationRequested)
            {
                return;
            }
            catch (Exception)
            {
                RestoreConfig(configPath, previous);
                try
                {
                    await backend.ReloadAsync(lifetime.Token);
                }
                catch (Exception)
                {
                    // The restored config will be applied on the next manual retry.
                }
                Reply(id, command, Failure("reload_failed", reloadFailureMessage));
                return;
            }

            try
            {
                Reply(id, command, new JsonObject
                {
                    ["ok"] = true,
                    ["platform"] = platform,
                    ["account"] = account,
                    ["platforms"] = PlatformState(),
                });
            }
            catch (Exception error) when (error is IOException or UnauthorizedAccessException or InvalidDataException)
            {
                Reply(id, command, new JsonObject { ["ok"] = true, ["platform"] = platform });
            }
        }
        finally
        {
            accountChanges.Release();
        }
    }

    private JsonObject PlatformState()
    {
        var platforms = new JsonObject();
        foreach ((string platform, PlatformBinding binding) in SetupConfiguration.LoadState(options))
        {
            platforms[platform] = new JsonObject
            {
                ["configured"] = binding.Configured,
                ["account"] = binding.Account,
            };
        }
        return platforms;
    }

    private static JsonObject Failure(string code, string message) => new()
    {
        ["ok"] = false,
        ["code"] = code,
        ["message"] = message,
    };

    private void Reply(string id, string command, JsonObject payload)
    {
        var reply = new JsonObject
        {
            ["type"] = "xunhub:sources-reply",
            ["id"] = id,
            ["command"] = command,
        };
        foreach ((string key, JsonNode? value) in payload)
            reply[key] = value?.DeepClone();
        PostJson(reply);
    }

    private void PostJson(JsonObject message)
    {
        try
        {
            webView?.CoreWebView2?.PostWebMessageAsJson(message.ToJsonString());
        }
        catch (InvalidOperationException)
        {
            // The WebView can be torn down while a reply is being prepared.
        }
    }

    private static string StringValue(JsonObject message, string field) =>
        message[field] is JsonValue value && value.TryGetValue(out string? text) ? text ?? "" : "";

    private static void RestoreConfig(string path, string? previous)
    {
        try
        {
            if (previous is null)
            {
                File.Delete(path);
                return;
            }
            File.WriteAllText(path, previous);
        }
        catch (Exception error) when (error is IOException or UnauthorizedAccessException)
        {
            // The caller still reports the reload failure; a later retry rewrites the config.
        }
    }

    private void OnNewWindowRequested(object? sender, CoreWebView2NewWindowRequestedEventArgs e)
    {
        e.Handled = true;
        if (!e.IsUserInitiated || lifetime.IsCancellationRequested)
            return;

        var address = e.Uri;
        if (IsSameOrigin(address))
            BeginInvoke(() => webView?.CoreWebView2?.Navigate(address));
        else
            OpenExternalLink(address);
    }

    private void OnWebViewProcessFailed(object? sender, CoreWebView2ProcessFailedEventArgs e)
    {
        if (lifetime.IsCancellationRequested || !IsHandleCreated ||
            e.ProcessFailedKind is not (CoreWebView2ProcessFailedKind.BrowserProcessExited
            or CoreWebView2ProcessFailedKind.RenderProcessExited))
            return;

        var failedView = webView;
        BeginInvoke(() =>
        {
            if (lifetime.IsCancellationRequested || failedView != webView)
                return;

            ResetWebView();
            ShowStatus("桌面界面意外关闭，请重试。", retry: true);
        });
    }

    private bool IsSameOrigin(string address) =>
        overview is not null && Uri.TryCreate(address, UriKind.Absolute, out var uri) &&
        uri.Scheme == overview.Scheme && uri.Host == overview.Host && uri.Port == overview.Port &&
        uri.UserInfo.Length == 0;

    private void OpenExternalLink(string address)
    {
        if (!Uri.TryCreate(address, UriKind.Absolute, out var uri) ||
            (uri.Scheme != Uri.UriSchemeHttps && uri.Scheme != Uri.UriSchemeHttp) ||
            uri.UserInfo.Length != 0 || uri.IsLoopback || uri.HostNameType == UriHostNameType.Unknown)
            return;

        try
        {
            using var process = Process.Start(new ProcessStartInfo(uri.AbsoluteUri) { UseShellExecute = true });
        }
        catch (Win32Exception)
        {
            MessageBox.Show(this, "无法在默认浏览器中打开这个链接。", "XunHub", MessageBoxButtons.OK,
                MessageBoxIcon.Information);
        }
    }

    private void ShowStatus(string message, bool retry = false)
    {
        statusLabel.Text = message;
        retryButton.Visible = retry;
        statusPanel.Show();
        statusPanel.BringToFront();
    }

    private void ResetWebView()
    {
        if (webView is not { } view)
            return;

        webView = null;
        Controls.Remove(view);
        view.Dispose();
    }
}
