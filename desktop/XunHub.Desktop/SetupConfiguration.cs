using System.IO;
using System.Security.Cryptography;
using System.Text;
using System.Text.Json;
using System.Text.Json.Nodes;

namespace XunHub.Desktop;

internal sealed record PlatformBinding(bool Configured, string Account)
{
    public static PlatformBinding Missing { get; } = new(false, "");
}

internal static class SetupConfiguration
{
    public static void CreateDefault(DesktopOptions options)
    {
        string path = options.EffectiveConfigPath;
        if (File.Exists(path))
            return;

        var config = new JsonObject
        {
            ["local_digest"] = new JsonObject
            {
                ["enabled"] = options.HasBundledModel,
                ["server_file"] = options.HasBundledModel ? options.BundledServerPath : "",
                ["model_file"] = options.HasBundledModel ? options.BundledModelPath : "",
            },
            ["qq_database"] = new JsonObject { ["enabled"] = false },
            ["qq_background"] = new JsonObject { ["enabled"] = false },
            ["wechat_database"] = new JsonObject { ["enabled"] = false },
        };
        WriteObject(path, config, overwrite: false);
    }

    public static void EnsureUiState(DesktopOptions options, bool firstRun)
    {
        string path = Path.Combine(options.DataDirectory, "ui-state.json");
        if (File.Exists(path))
            return;

        // The mark is written before the backend starts so an automatically
        // created history database or default config cannot mask a fresh install.
        var state = firstRun
            ? new JsonObject
            {
                ["version"] = 1,
                ["sources_intro_shown"] = false,
                ["onboarding"] = new JsonObject { ["status"] = "pending", ["step"] = 1 },
            }
            : new JsonObject
            {
                ["version"] = 1,
                ["sources_intro_shown"] = true,
                ["onboarding"] = new JsonObject { ["status"] = "done", ["step"] = 0 },
            };
        WriteObject(path, state, overwrite: false);
    }

    public static IReadOnlyDictionary<string, PlatformBinding> LoadState(DesktopOptions options)
    {
        string path = options.EffectiveConfigPath;
        JsonObject config = ReadObject(path);
        JsonNode? qq = config["qq_database"];
        JsonNode? wechat = config["wechat_database"];
        string qqDirectory = IsEnabled(qq) ? Resolve(ReadText(qq, "account_dir"), path) : "";
        string wechatDirectory = IsEnabled(wechat)
            ? ReadBindingDirectory(Resolve(ReadText(wechat, "binding_file"), path))
            : "";
        return new Dictionary<string, PlatformBinding>
        {
            ["qq"] = Binding(qqDirectory),
            ["wechat"] = Binding(wechatDirectory),
        };
    }

    public static PlatformBinding SavePlatform(DesktopOptions options, string platform, string directory)
    {
        string path = options.EffectiveConfigPath;
        string selected = ValidateDirectory(directory, platform == "qq" ? "QQ" : "微信");
        if (selected.Length == 0)
            throw new InvalidDataException("请选择账号文件夹。");
        if (IsWithin(options.DataDirectory, selected) || IsWithin(Path.GetDirectoryName(path)!, selected))
            throw new InvalidDataException("XunHub 的数据和配置目录必须与客户端账号文件夹分开。");

        JsonObject config = ReadObject(path);
        if (platform == "qq")
        {
            string account = Path.GetFileName(selected);
            if (account.Length == 0 || !account.All(char.IsAsciiDigit))
                throw new InvalidDataException("请选择 QQ 的数字账号文件夹。");
            SwitchQqGroupPresets(config, account);
            config["qq_account_id"] = account;
            JsonObject qq = Section(config, "qq_database");
            qq["enabled"] = true;
            qq["account_dir"] = selected;
            Section(config, "qq_background")["enabled"] = false;
        }
        else if (platform == "wechat")
        {
            JsonObject wechat = Section(config, "wechat_database");
            string bindingPath = Resolve(ReadText(wechat, "binding_file"), path);
            if (!SamePath(ReadBindingDirectory(bindingPath), selected))
                wechat["binding_file"] = CreateOrReuseBinding(path, selected);
            wechat["enabled"] = true;
        }
        else
        {
            throw new InvalidDataException("不支持的消息平台。");
        }

        WriteObject(path, config, overwrite: true);
        return Binding(selected);
    }

    public static void DisablePlatform(DesktopOptions options, string platform)
    {
        string path = options.EffectiveConfigPath;
        JsonObject config = ReadObject(path);
        if (platform == "qq")
        {
            // Keep qq_account_id and the per-account group presets so the same
            // account can be reconnected without losing its followed chats.
            Section(config, "qq_database")["enabled"] = false;
            Section(config, "qq_background")["enabled"] = false;
        }
        else if (platform == "wechat")
        {
            // The binding file stays in place; reconnecting the same account
            // reuses its local session records.
            Section(config, "wechat_database")["enabled"] = false;
        }
        else
        {
            throw new InvalidDataException("不支持的消息平台。");
        }

        WriteObject(path, config, overwrite: true);
    }

    private static PlatformBinding Binding(string directory) =>
        directory.Length == 0 ? PlatformBinding.Missing : new PlatformBinding(true, Path.GetFileName(directory));

    private static void SwitchQqGroupPresets(JsonObject config, string selected)
    {
        string previous = ReadText(config, "qq_account_id");
        if (previous.Length == 0 || previous == selected)
            return;

        // Retain each account's manually configured group list without selecting it for another account.
        JsonObject presets = Section(config, "setup_qq_group_presets");
        if (config["qq_groups"] is JsonObject groups)
            presets[previous] = groups.DeepClone();
        config["qq_groups"] = presets[selected]?.DeepClone() ?? new JsonObject();
        presets.Remove(selected);
    }

    private static string CreateOrReuseBinding(string configPath, string accountDirectory)
    {
        string directory = Path.Combine(Path.GetDirectoryName(configPath)!, "wechat-bindings");
        // A directory keeps its own local binding and monitoring history when switching accounts.
        string slot = Convert.ToHexStringLower(SHA256.HashData(Encoding.UTF8.GetBytes(accountDirectory.ToUpperInvariant())))[..24];
        string path = Path.Combine(directory, $"wechat-{slot}.private.json");
        if (File.Exists(path))
        {
            if (SamePath(ReadBindingDirectory(path), accountDirectory))
                return path;
            path = Path.Combine(directory, $"wechat-{Guid.NewGuid():N}.private.json");
        }

        var binding = new JsonObject
        {
            ["account_dir"] = accountDirectory,
            ["account_id"] = Convert.ToHexStringLower(RandomNumberGenerator.GetBytes(10)),
            ["chats"] = new JsonArray(),
            ["since"] = DateTimeOffset.UtcNow.ToUnixTimeSeconds(),
            ["poll_seconds"] = 5,
        };
        WriteObject(path, binding, overwrite: false);
        return path;
    }

    private static string ReadBindingDirectory(string bindingPath)
    {
        if (bindingPath.Length == 0)
            return "";

        try
        {
            if (!File.Exists(bindingPath) || new FileInfo(bindingPath).Length > 65536)
                return "";
            var binding = ReadObject(bindingPath);
            string id = ReadText(binding, "account_id");
            string account = ReadText(binding, "account_dir");
            if (id.Length != 20 || !id.All(character => char.IsAsciiDigit(character) || character is >= 'a' and <= 'f')
                || !Path.IsPathFullyQualified(account))
                return "";
            return Path.TrimEndingDirectorySeparator(Path.GetFullPath(account));
        }
        catch (Exception error) when (error is IOException or UnauthorizedAccessException or ArgumentException or InvalidDataException)
        {
            // A stale or invalid binding can be repaired by explicitly selecting the folder again.
            return "";
        }
    }

    private static JsonObject ReadObject(string path)
    {
        if (!File.Exists(path))
            return new JsonObject();
        try
        {
            return JsonNode.Parse(File.ReadAllText(path)) as JsonObject
                ?? throw new InvalidDataException("配置文件需要是 JSON 对象。");
        }
        catch (JsonException)
        {
            throw new InvalidDataException("现有配置无法读取。请检查配置文件的 JSON 格式。");
        }
    }

    private static JsonObject Section(JsonObject parent, string field)
    {
        if (parent[field] is JsonObject section)
            return section;
        var newSection = new JsonObject();
        parent[field] = newSection;
        return newSection;
    }

    private static bool IsEnabled(JsonNode? section) =>
        section is JsonObject obj && obj["enabled"] is JsonValue value && value.TryGetValue(out bool enabled) && enabled;

    private static string ReadText(JsonNode? section, string field) =>
        section is JsonObject obj && obj[field] is JsonValue value && value.TryGetValue(out string? text) ? text ?? "" : "";

    private static string Resolve(string path, string configPath)
    {
        if (string.IsNullOrWhiteSpace(path))
            return "";
        if (path.StartsWith("~/", StringComparison.Ordinal) || path.StartsWith(@"~\", StringComparison.Ordinal))
            path = Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.UserProfile), path[2..]);
        return Path.TrimEndingDirectorySeparator(Path.GetFullPath(path, Path.GetDirectoryName(configPath)!));
    }

    private static bool SamePath(string current, string selected) =>
        current.Length > 0 && selected.Length > 0 && string.Equals(current, selected, StringComparison.OrdinalIgnoreCase);

    private static bool IsWithin(string parent, string path)
    {
        string relative = Path.GetRelativePath(parent, path);
        return relative != ".." && !relative.StartsWith($"..{Path.DirectorySeparatorChar}", StringComparison.Ordinal)
            && !Path.IsPathRooted(relative);
    }

    private static string ValidateDirectory(string path, string platform)
    {
        if (string.IsNullOrWhiteSpace(path))
            return "";
        if (!Path.IsPathFullyQualified(path) || !Directory.Exists(path))
            throw new InvalidDataException($"请选择有效的{platform}账号文件夹。");
        return Path.TrimEndingDirectorySeparator(Path.GetFullPath(path));
    }

    public static void WriteObject(string path, JsonObject value, bool overwrite)
    {
        string directory = Path.GetDirectoryName(path)!;
        Directory.CreateDirectory(directory);
        string temporary = Path.Combine(directory, $"setup-{Guid.NewGuid():N}.tmp");
        try
        {
            using (var file = new FileStream(temporary, FileMode.CreateNew, FileAccess.Write, FileShare.None))
            {
                JsonSerializer.Serialize(file, value, new JsonSerializerOptions { WriteIndented = true });
                file.Flush(flushToDisk: true);
            }
            File.Move(temporary, path, overwrite);
        }
        finally
        {
            File.Delete(temporary);
        }
    }
}
