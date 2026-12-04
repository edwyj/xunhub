using System.Security.Cryptography;
using System.Text;

namespace XunHub.Desktop;

internal sealed record DesktopOptions(
    string ProjectDirectory, string DataDirectory, string? ConfigPath, int Port, bool WindowOnly, bool Background)
{
    public string InstanceKey => Convert.ToHexStringLower(
        SHA256.HashData(Encoding.UTF8.GetBytes(DataDirectory.ToLowerInvariant())));

    public static DesktopOptions Parse(string[] args)
    {
        string? project = null;
        string? data = null;
        string? config = null;
        int port = 18767;
        bool windowOnly = false;
        bool background = false;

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

        string root = project is null ? FindProject() : Path.GetFullPath(project);
        if (!HasRuntime(root))
            throw new ArgumentException("找不到 XunHub 项目。请从项目内的发布目录启动桌面版。");
        string dataDirectory = Path.TrimEndingDirectorySeparator(Path.GetFullPath(data ?? Path.Combine(root, "data")));
        return new DesktopOptions(root, dataDirectory, config is null ? null : Path.GetFullPath(config),
                                  port, windowOnly, background);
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
}
