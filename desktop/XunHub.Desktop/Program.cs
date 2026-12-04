namespace XunHub.Desktop;

internal static class Program
{
    [STAThread]
    private static int Main(string[] args)
    {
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
        using var shutdown = new EventWaitHandle(false, EventResetMode.AutoReset,
            $@"Local\XunHub.Window.Stop.{instance}");
        using var singleWindow = new Mutex(false, $@"Local\XunHub.Window.{instance}");
        if (!TryOwnWindow(singleWindow))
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

    private static bool TryOwnWindow(Mutex mutex)
    {
        try
        {
            return mutex.WaitOne(0);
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
