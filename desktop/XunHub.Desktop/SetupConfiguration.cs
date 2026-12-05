using System.IO;
using System.Security.Cryptography;
using System.Text;
using System.Text.Json;
using System.Text.Json.Nodes;

namespace XunHub.Desktop;

internal sealed record SetupConfiguration(
    string QqDirectory, string WechatDirectory, bool LocalDigestEnabled, string ServerFile, string ModelFile)
{
    public static SetupConfiguration Load(DesktopOptions options)
    {
        string path = options.EffectiveConfigPath;
        JsonObject config = ReadObject(path);
        JsonNode? qq = config["qq_database"];
        JsonNode? wechat = config["wechat_database"];
        JsonNode? digest = config["local_digest"];
        string server = Resolve(ReadText(digest, "server_file"), path);
        string model = Resolve(ReadText(digest, "model_file"), path);
        if (SamePath(server, options.BundledServerPath) && SamePath(model, options.BundledModelPath))
            (server, model) = ("", "");

        return new SetupConfiguration(
            IsEnabled(qq) ? Resolve(ReadText(qq, "account_dir"), path) : "",
            IsEnabled(wechat) ? ReadBindingDirectory(Resolve(ReadText(wechat, "binding_file"), path)) : "",
            IsEnabled(digest) || (!File.Exists(path) && options.HasBundledModel),
            server,
            model);
    }

    public void Save(DesktopOptions options)
    {
        string path = options.EffectiveConfigPath;
        JsonObject config = ReadObject(path);
        string qqDirectory = ValidateDirectory(QqDirectory, "QQ");
        string wechatDirectory = ValidateDirectory(WechatDirectory, "微信");
        string qqAccount = Path.GetFileName(qqDirectory);
        if (qqDirectory.Length > 0 && (qqAccount.Length == 0 || !qqAccount.All(char.IsAsciiDigit)))
            throw new InvalidDataException("请选择 QQ 的数字账号文件夹。");
        foreach (string source in new[] { qqDirectory, wechatDirectory })
        {
            if (source.Length > 0 && (IsWithin(source, options.DataDirectory) || IsWithin(source, path)))
                throw new InvalidDataException("XunHub 的数据和配置目录必须与客户端账号文件夹分开。");
        }

        JsonObject digest = Section(config, "local_digest");
        ConfigureDigest(digest, options);

        JsonObject qq = Section(config, "qq_database");
        qq["enabled"] = qqDirectory.Length > 0;
        if (qqDirectory.Length > 0)
        {
            SwitchQqGroupPresets(config, qqAccount);
            config["qq_account_id"] = qqAccount;
            qq["account_dir"] = qqDirectory;
            Section(config, "qq_background")["enabled"] = false;
        }

        JsonObject wechat = Section(config, "wechat_database");
        wechat["enabled"] = wechatDirectory.Length > 0;
        if (wechatDirectory.Length > 0)
        {
            string bindingPath = Resolve(ReadText(wechat, "binding_file"), path);
            if (!SamePath(ReadBindingDirectory(bindingPath), wechatDirectory))
                wechat["binding_file"] = CreateOrReuseBinding(path, wechatDirectory);
        }

        WriteObject(path, config, overwrite: true);
    }

    private void ConfigureDigest(JsonObject digest, DesktopOptions options)
    {
        bool hasPaths = ReadText(digest, "server_file").Length > 0 || ReadText(digest, "model_file").Length > 0;
        bool existingExternal = !hasPaths && IsEnabled(digest);
        digest["enabled"] = LocalDigestEnabled;
        if (!LocalDigestEnabled)
        {
            if (!hasPaths && options.HasBundledModel)
            {
                digest["server_file"] = options.BundledServerPath;
                digest["model_file"] = options.BundledModelPath;
            }
            return;
        }

        string server = ServerFile;
        string model = ModelFile;
        if (server.Length == 0 && model.Length == 0)
        {
            if (options.HasBundledModel)
                (server, model) = (options.BundledServerPath, options.BundledModelPath);
            else if (existingExternal)
                return;
        }

        digest["server_file"] = ValidateFile(server, ".exe", "请选择有效的 llama-server.exe 文件。");
        digest["model_file"] = ValidateFile(model, ".gguf", "请选择有效的 GGUF 模型文件。");
    }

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

    private static string ValidateFile(string path, string extension, string message)
    {
        if (!Path.IsPathFullyQualified(path) || !File.Exists(path)
            || !string.Equals(Path.GetExtension(path), extension, StringComparison.OrdinalIgnoreCase))
            throw new InvalidDataException(message);
        return Path.GetFullPath(path);
    }

    private static void WriteObject(string path, JsonObject value, bool overwrite)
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
