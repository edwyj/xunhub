using System.ComponentModel;
using System.Diagnostics;
using System.Globalization;
using System.Reflection;
using System.Runtime.InteropServices;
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

    private readonly Func<CancellationToken, Task<Uri>> connect;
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

    public MainWindow(Func<CancellationToken, Task<Uri>> connect)
    {
        this.connect = connect;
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
            var address = await connect(cancellationToken);
            cancellationToken.ThrowIfCancellationRequested();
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
        core.Settings.IsWebMessageEnabled = false;
        core.Settings.AreDevToolsEnabled = false;
        core.Settings.IsStatusBarEnabled = false;
        core.NavigationStarting += OnNavigationStarting;
        core.FrameNavigationStarting += (_, args) => args.Cancel = !IsSameOrigin(args.Uri);
        core.NavigationCompleted += OnNavigationCompleted;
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
