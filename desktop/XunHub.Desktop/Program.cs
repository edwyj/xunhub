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

        using var activation = new EventWaitHandle(false, EventResetMode.AutoReset,
            $@"Local\XunHub.Window.Activate.{instance}");
        using var sourcesRequested = new EventWaitHandle(false, EventResetMode.AutoReset,
            $@"Local\XunHub.Window.Sources.{instance}");
        using var shutdown = new EventWaitHandle(false, EventResetMode.AutoReset,
            $@"Local\XunHub.Window.Stop.{instance}");
        using var singleWindow = new Mutex(false, $@"Local\XunHub.Window.{instance}");
        if (!TryOwnWindow(singleWindow, options.Setup ? 3000 : 0))
        {
            activation.Set();
            if (options.Setup)
                sourcesRequested.Set();
            return 0;
        }

        try
        {
            // Only the instance that owns the window may create a profile, so
            // two entries started together cannot race the first-run files.
            if (!options.WindowOnly)
                PrepareProfile(options);

            using var backend = new BackendConnection(options);
            using var window = new MainWindow(options, backend, openSourcesOnStart: options.Setup);
            // Create the handle on this thread before registering wait callbacks.
            _ = window.Handle;
            var openWait = Listen(activation, window, () =>
            {
                if (window.WindowState == FormWindowState.Minimized)
                    window.WindowState = FormWindowState.Normal;
                window.Activate();
            });
            var sourcesWait = Listen(sourcesRequested, window, window.ShowSources);
            var stopWait = Listen(shutdown, window, window.Close);
            try
            {
                Application.Run(window);
            }
            finally
            {
                openWait.Unregister(null);
                sourcesWait.Unregister(null);
                stopWait.Unregister(null);
            }
        }
        finally
        {
            singleWindow.ReleaseMutex();
        }
        return 0;
    }

    private static void PrepareProfile(DesktopOptions options)
    {
        if (!options.IsPackaged)
            return;

        // Decide from the profile as it was found, before any default config
        // or history database is written below. A profile that already holds a
        // history database is an existing user even if its config is missing.
        bool firstRun = !File.Exists(options.EffectiveConfigPath) &&
                        !File.Exists(Path.Combine(options.DataDirectory, "xunhub.sqlite3"));
        SetupConfiguration.CreateDefault(options);
        SetupConfiguration.EnsureUiState(options, firstRun);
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
