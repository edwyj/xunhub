using System.Security.Cryptography;
using System.Text;

namespace XunHub.Desktop;

internal sealed record DesktopOptions(
    string ProjectDirectory, string DataDirectory, string? ConfigPath, int Port, bool WindowOnly, bool Background,
    bool Setup)
{
    public string InstanceKey => Convert.ToHexStringLower(
        SHA256.HashData(Encoding.UTF8.GetBytes(DataDirectory.ToLowerInvariant())));
    public string BundledPythonPath => BundledPython(ProjectDirectory);
    public bool IsPackaged => File.Exists(BundledPythonPath);
    public string BundledServerPath => Path.Combine(ProjectDirectory, "runtime", "llama", "llama-server.exe");
    public string BundledModelPath => Path.Combine(ProjectDirectory, "models", "Qwen3.5-2B-Q4_K_M.gguf");
    public bool HasBundledModel => IsPackaged && File.Exists(BundledServerPath) && File.Exists(BundledModelPath);
    public string EffectiveConfigPath => ConfigPath ?? Path.Combine(
        IsPackaged ? DataDirectory : ProjectDirectory, "config", "local.json");

    public static DesktopOptions Parse(string[] args)
    {
        string? project = null;
        string? data = null;
        string? config = null;
        int port = 18767;
        bool windowOnly = false;
        bool background = false;
        bool setup = false;

        for (int index = 0; index < args.Length; index++)
        {
            string option = args[index];
            switch (option)
            {
                case "--window-only":
                    windowOnly = true;
                    break;
                case "--background":
                    background = true;
                    break;
                case "--setup":
                    setup = true;
                    break;
                case "--project-dir":
                    project = ReadValue();
                    break;
                case "--data-dir":
                    data = ReadValue();
                    break;
                case "--config":
                    config = ReadValue();
                    break;
                case "--port":
                    if (!int.TryParse(ReadValue(), out port) || port is < 1 or > 65535)
                        throw new ArgumentException("端口须为 1 到 65535 之间的整数。");
                    break;
                default:
                    throw new ArgumentException($"无法识别启动参数 {option}。");
            }

            string ReadValue()
            {
                if (++index >= args.Length || args[index].StartsWith("--", StringComparison.Ordinal))
                    throw new ArgumentException($"启动参数 {option} 缺少值。");
                return args[index];
            }
        }

        if (windowOnly && background)
            throw new ArgumentException("仅打开窗口与后台启动不能同时使用。");
        if (setup && (windowOnly || background))
            throw new ArgumentException("设置向导需要在桌面模式中打开。");

        string root = project is null ? FindProject() : Path.GetFullPath(project);
        if (!HasRuntime(root))
            throw new ArgumentException("找不到 XunHub 项目。请从项目内的发布目录启动桌面版。");
        string defaultData = File.Exists(BundledPython(root))
            ? Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData), "XunHub")
            : Path.Combine(root, "data");
        string dataDirectory = Path.TrimEndingDirectorySeparator(Path.GetFullPath(data ?? defaultData));
        return new DesktopOptions(root, dataDirectory, config is null ? null : Path.GetFullPath(config),
                                  port, windowOnly, background, setup);
    }

    private static string FindProject()
    {
        for (DirectoryInfo? directory = new(AppContext.BaseDirectory); directory is not null; directory = directory.Parent)
        {
            if (HasRuntime(directory.FullName))
                return directory.FullName;
        }
        throw new ArgumentException("找不到 XunHub 项目。请从项目内的发布目录启动桌面版。");
    }

    private static bool HasRuntime(string directory) => File.Exists(Path.Combine(directory, "xunhub", "runtime.py"));

    private static string BundledPython(string directory) => Path.Combine(directory, "runtime", "python", "python.exe");
}
