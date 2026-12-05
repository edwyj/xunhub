using System.Runtime.InteropServices;

namespace XunHub.Desktop;

internal static class Program
{
    // An explicit AppUserModelID keeps the shell from resolving the taskbar
    // button to the Start Menu shortcut, whose static icon cannot follow the
    // light/dark window icon selected by MainWindow.
    private const string AppUserModelId = "XunHub.Desktop";

    [DllImport("shell32.dll", CharSet = CharSet.Unicode)]
    private static extern int SetCurrentProcessExplicitAppUserModelID(string applicationId);

    [STAThread]
    private static int Main(string[] args)
    {
        _ = SetCurrentProcessExplicitAppUserModelID(AppUserModelId);
        DesktopOptions options;
        try
        {
            options = DesktopOptions.Parse(args);
        }
        catch (ArgumentException error)
        {
            if (!args.Contains("--background"))
                MessageBox.Show(error.Message, "XunHub", MessageBoxButtons.OK, MessageBoxIcon.Error);
            return 1;
        }
        if (options.Background)
            return StartInBackground(options);

        ApplicationConfiguration.Initialize();
        string instance = options.InstanceKey;
        bool firstLaunch = options.IsPackaged && !options.WindowOnly && !File.Exists(options.EffectiveConfigPath);
        if (options.Setup || firstLaunch)
        {
            using var singleSetup = new Mutex(false, $@"Local\XunHub.Setup.{instance}");
            if (!TryOwnWindow(singleSetup))
                return 0;
            try
            {
                if (!RunSetup(options, firstLaunch))
                    return 0;
            }
            finally
            {
                singleSetup.ReleaseMutex();
            }
        }

        using var activation = new EventWaitHandle(false, EventResetMode.AutoReset,
            $@"Local\XunHub.Window.Activate.{instance}");
        using var shutdown = new EventWaitHandle(false, EventResetMode.AutoReset,
            $@"Local\XunHub.Window.Stop.{instance}");
        using var singleWindow = new Mutex(false, $@"Local\XunHub.Window.{instance}");
        if (!TryOwnWindow(singleWindow, options.Setup ? 3000 : 0))
        {
            activation.Set();
            return 0;
        }

        try
        {
            using var backend = new BackendConnection(options);
            using var window = new MainWindow(backend.ConnectAsync);
            // Create the handle on this thread before registering wait callbacks.
            _ = window.Handle;
            var openWait = Listen(activation, window, () =>
            {
                if (window.WindowState == FormWindowState.Minimized)
                    window.WindowState = FormWindowState.Normal;
                window.Activate();
            });
            var stopWait = Listen(shutdown, window, window.Close);
            try
            {
                Application.Run(window);
            }
            finally
            {
                openWait.Unregister(null);
                stopWait.Unregister(null);
            }
        }
        finally
        {
            singleWindow.ReleaseMutex();
        }
        return 0;
    }

    private static int StartInBackground(DesktopOptions options)
    {
        using var backend = new BackendConnection(options);
        try
        {
            backend.ConnectAsync(CancellationToken.None).GetAwaiter().GetResult();
            return 0;
        }
        catch (BackendConnectionException error)
        {
            try
            {
                Directory.CreateDirectory(options.DataDirectory);
                File.AppendAllText(
                    Path.Combine(options.DataDirectory, "desktop-startup.log"),
                    $"[{DateTime.Now:yyyy-MM-dd HH:mm:ss}] {error.Message}{Environment.NewLine}");
            }
            catch (Exception logError) when (logError is IOException or UnauthorizedAccessException)
            {
                // Background startup cannot block on diagnostics I/O.
            }
            return 1;
        }
    }

    private static bool RunSetup(DesktopOptions options, bool firstLaunch)
    {
        try
        {
            using var backend = new BackendConnection(options);
            var settings = SetupConfiguration.Load(options);
            if (backend.ReadModelEnabledOverride() is bool modelEnabled)
                settings = settings with { LocalDigestEnabled = modelEnabled };
            using var setup = new SetupWindow(settings, options.HasBundledModel, options);
            if (setup.ShowDialog() != DialogResult.OK)
            {
                if (!firstLaunch)
                    return false;
                new SetupConfiguration("", "", false, "", "").Save(options);
                return true;
            }

            setup.Settings.Save(options);
            Task.Run(backend.StopConfiguredInstanceAsync).GetAwaiter().GetResult();
            backend.ResetModelEnabledOverride();
            return true;
        }
        catch (BackendConnectionException error)
        {
            MessageBox.Show(error.Message, "XunHub", MessageBoxButtons.OK, MessageBoxIcon.Warning);
        }
        catch (InvalidDataException error)
        {
            MessageBox.Show(error.Message, "XunHub", MessageBoxButtons.OK, MessageBoxIcon.Warning);
        }
        catch (Exception error) when (error is IOException or UnauthorizedAccessException or ArgumentException
                                     or System.Text.Json.JsonException or InvalidOperationException
                                     or System.ComponentModel.Win32Exception)
        {
            MessageBox.Show("无法保存设置。请确认选择的目录和文件仍可访问，再打开设置向导。", "XunHub",
                            MessageBoxButtons.OK, MessageBoxIcon.Warning);
        }
        return false;
    }

    private static bool TryOwnWindow(Mutex mutex, int timeout = 0)
    {
        try
        {
            return mutex.WaitOne(timeout);
        }
        catch (AbandonedMutexException)
        {
            return true;
        }
    }

    private static RegisteredWaitHandle Listen(EventWaitHandle signal, Form window, Action action)
    {
        return ThreadPool.RegisterWaitForSingleObject(signal, (_, _) =>
        {
            try
            {
                window.BeginInvoke(action);
            }
            catch (InvalidOperationException)
            {
                // A signal can arrive as the window is being disposed.
            }
        }, null, Timeout.Infinite, executeOnlyOnce: false);
    }
}
