using System.Drawing.Drawing2D;
using System.IO;
using System.Reflection;
using System.Runtime.InteropServices;

namespace XunHub.Desktop;

internal sealed class SetupWindow : Form
{
    private const int WmSettingChange = 0x001A;
    private const int WmSystemColorChange = 0x0015;
    private const int WmThemeChanged = 0x031A;
    private const int WmDpiChanged = 0x02E0;
    private const int WmSetIcon = 0x0080;
    private const int IconSmall = 0;
    private const int SmCxSmIcon = 49;
    private const int SmCySmIcon = 50;
    private const string DarkIconResource = "XunHub.Desktop.favicon-dark.ico";
    private const string LightIconResource = "XunHub.Desktop.favicon-light.ico";
    private const uint DwmUseImmersiveDarkMode = 20;
    private const uint RedrawInvalidate = 0x0001;
    private const uint RedrawFrame = 0x0400;

    private readonly TextBox qqDirectory;
    private readonly TextBox wechatDirectory;
    private readonly TextBox serverFile;
    private readonly TextBox modelFile;
    private readonly SetupCheckBox modelEnabled;
    private readonly SetupComboBox modelChoice;
    private readonly Label errorLabel;
    private readonly Label qqStatus;
    private readonly Label wechatStatus;
    private readonly Label brandTitle;
    private readonly PictureBox brandMark;
    private readonly Font headingFont;
    private readonly Font sectionFont;
    private readonly bool hasPresetModel;
    private readonly AccountDiscovery? accountDiscovery;
    private readonly List<ISetupThemedControl> themedControls = new();
    private readonly List<(Label Label, LabelRole Role)> labels = new();
    private readonly List<Panel> dividers = new();
    private readonly List<Control> backgroundControls = new();
    private SetupPalette palette;
    private Icon? windowIcon;
    private Image? brandImage;

    private enum LabelRole
    {
        Text,
        Muted,
        Accent,
    }

    public SetupConfiguration Settings { get; private set; }

    public SetupWindow(SetupConfiguration initial, bool hasBundledModel, DesktopOptions? options = null)
    {
        accountDiscovery = options is null ? null : new AccountDiscovery(options);
        bool hasConfiguredService = !hasBundledModel && initial.LocalDigestEnabled
            && initial.ServerFile.Length == 0 && initial.ModelFile.Length == 0;
        hasPresetModel = hasBundledModel || hasConfiguredService;
        Settings = initial;
        palette = SetupPalette.Read();

        Text = "XunHub 设置";
        AutoScaleMode = AutoScaleMode.Dpi;
        ClientSize = new Size(660, 640);
        MinimumSize = new Size(520, 560);
        StartPosition = FormStartPosition.CenterScreen;
        MaximizeBox = false;
        MinimizeBox = false;
        BackColor = palette.Background;
        ForeColor = palette.Text;
        Font = SystemFonts.MessageBoxFont ?? SystemFonts.DefaultFont;
        headingFont = new Font("Segoe UI", 18, FontStyle.Bold | FontStyle.Italic);
        sectionFont = new Font(Font, FontStyle.Bold);

        var layout = new TableLayoutPanel
        {
            Dock = DockStyle.Fill,
            ColumnCount = 1,
            RowCount = 3,
            Padding = new Padding(24, 24, 24, 24),
            Margin = Padding.Empty,
            BackColor = palette.Background,
        };
        layout.ColumnStyles.Add(new ColumnStyle(SizeType.Percent, 100));
        layout.RowStyles.Add(new RowStyle(SizeType.AutoSize));
        layout.RowStyles.Add(new RowStyle(SizeType.Percent, 100));
        layout.RowStyles.Add(new RowStyle(SizeType.AutoSize));
        TrackBackground(layout);
        Controls.Add(layout);

        var brand = new FlowLayoutPanel
        {
            AutoSize = true,
            AutoSizeMode = AutoSizeMode.GrowAndShrink,
            WrapContents = false,
            FlowDirection = FlowDirection.LeftToRight,
            Dock = DockStyle.Top,
            Margin = new Padding(0, 0, 0, 16),
            BackColor = palette.Background,
        };
        TrackBackground(brand);
        brandMark = new PictureBox
        {
            Size = new Size(34, 34),
            SizeMode = PictureBoxSizeMode.Zoom,
            Margin = new Padding(0, 0, 10, 0),
            BackColor = palette.Background,
        };
        TrackBackground(brandMark);
        brandTitle = new Label
        {
            AutoSize = false,
            Size = new Size(240, 34),
            TextAlign = ContentAlignment.MiddleLeft,
            Text = "XunHub",
            Font = headingFont,
            Margin = Padding.Empty,
            UseMnemonic = false,
            BackColor = palette.Background,
            ForeColor = palette.Text,
        };
        backgroundControls.Add(brandTitle);
        brand.Controls.Add(brandMark);
        brand.Controls.Add(brandTitle);
        layout.Controls.Add(brand, 0, 0);

        var viewport = new Panel
        {
            Dock = DockStyle.Fill,
            AutoScroll = true,
            Margin = Padding.Empty,
            BackColor = palette.Background,
        };
        TrackBackground(viewport);
        layout.Controls.Add(viewport, 0, 1);

        var fields = NewStack();
        viewport.Controls.Add(fields);

        AddSection(fields, "消息来源", first: true);
        AddNote(fields, "在已登录的客户端设置里可查看文件存储位置。打开 XunHub 后再选择关注的会话。");
        qqStatus = CreateStatus("QQ");
        qqDirectory = AddPath(fields, "QQ", "QQ 账号目录", "数字账号文件夹", initial.QqDirectory,
            value => PickFolder("选择 QQ 的数字账号文件夹", value, "Tencent Files"), "qq", qqStatus);
        wechatStatus = CreateStatus("微信");
        wechatDirectory = AddPath(fields, "微信", "微信账号目录", "微信账号文件夹", initial.WechatDirectory,
            value => PickFolder("选择微信的账号文件夹", value, "xwechat_files", "WeChat Files"), "wechat", wechatStatus);

        AddSection(fields, "本地摘要", first: false);
        modelEnabled = new SetupCheckBox(palette)
        {
            Text = "启用本地摘要",
            Checked = initial.LocalDigestEnabled,
            Margin = new Padding(0, 2, 0, 6),
        };
        themedControls.Add(modelEnabled);
        AddRow(fields, modelEnabled);
        AddNote(fields, hasBundledModel ? "使用本机 CPU，空闲后释放模型。" : "使用本机 CPU，需要推理程序和 GGUF 模型文件。");

        var modelOptions = NewStack();
        AddRow(fields, modelOptions);
        modelChoice = new SetupComboBox(palette)
        {
            AccessibleName = "本地摘要使用的模型",
            Dock = DockStyle.Top,
            Margin = new Padding(0, 0, 0, 8),
        };
        themedControls.Add(modelChoice);
        if (hasPresetModel)
            modelChoice.AddItem(hasBundledModel ? "内置 Qwen3.5-2B" : "现有本地推理服务");
        modelChoice.AddItem("选择自己的模型文件");
        modelChoice.SelectedIndex = hasPresetModel && (initial.ServerFile.Length > 0 || initial.ModelFile.Length > 0) ? 1 : 0;
        modelChoice.Visible = hasPresetModel;
        AddRow(modelOptions, modelChoice);

        var customFiles = NewStack();
        AddRow(modelOptions, customFiles);
        serverFile = AddPath(customFiles, "程序", "推理程序", "llama-server.exe", initial.ServerFile,
            value => PickFile("选择 llama-server.exe", "可执行文件 (*.exe)|*.exe", value));
        modelFile = AddPath(customFiles, "模型", "模型文件", "GGUF 模型文件", initial.ModelFile,
            value => PickFile("选择 GGUF 模型文件", "GGUF 模型 (*.gguf)|*.gguf", value));

        void RefreshModelOptions()
        {
            modelOptions.Visible = modelEnabled.Checked;
            customFiles.Visible = !UsesPresetModel;
        }

        modelEnabled.CheckedChanged += (_, _) => RefreshModelOptions();
        modelChoice.SelectedIndexChanged += (_, _) => RefreshModelOptions();
        RefreshModelOptions();

        var footer = NewStack();
        footer.Margin = new Padding(0, 8, 0, 0);
        layout.Controls.Add(footer, 0, 2);
        errorLabel = Caption(string.Empty, role: LabelRole.Accent);
        errorLabel.Visible = false;
        errorLabel.Margin = new Padding(0, 0, 0, 8);
        KeepWithin(footer, errorLabel);
        AddRow(footer, errorLabel);

        var actions = new FlowLayoutPanel
        {
            Dock = DockStyle.Top,
            AutoSize = true,
            WrapContents = false,
            FlowDirection = FlowDirection.RightToLeft,
            Margin = Padding.Empty,
            BackColor = palette.Background,
        };
        TrackBackground(actions);
        var save = NewButton("保存并打开", primary: true);
        save.Click += (_, _) => Save();
        var skip = NewButton("稍后设置");
        skip.DialogResult = DialogResult.Cancel;
        actions.Controls.Add(save);
        actions.Controls.Add(skip);
        AddRow(footer, actions);
        AcceptButton = save;
        CancelButton = skip;

        // WinForms only performs DPI scaling when the design dimensions are
        // (re)applied after the controls exist. Setting this in the constructor
        // before Controls.Add leaves every fixed pixel size at 96-DPI values,
        // so a 150% or 200% display clips labels and oversized fonts.
        AutoScaleDimensions = new SizeF(96F, 96F);
    }

    private TableLayoutPanel NewStack()
    {
        var panel = new TableLayoutPanel
        {
            AutoSize = true,
            AutoSizeMode = AutoSizeMode.GrowAndShrink,
            ColumnCount = 1,
            Dock = DockStyle.Top,
            Margin = Padding.Empty,
            BackColor = palette.Background,
        };
        panel.ColumnStyles.Add(new ColumnStyle(SizeType.Percent, 100));
        TrackBackground(panel);
        return panel;
    }

    private static void AddRow(TableLayoutPanel panel, Control control)
    {
        int row = panel.RowCount;
        panel.RowCount = row + 1;
        panel.RowStyles.Add(new RowStyle(SizeType.AutoSize));
        panel.Controls.Add(control, 0, row);
    }

    private void AddSection(TableLayoutPanel layout, string name, bool first)
    {
        if (!first)
        {
            var divider = new Panel
            {
                Dock = DockStyle.Top,
                Height = 1,
                MinimumSize = new Size(0, 1),
                Margin = new Padding(0, 14, 0, 14),
                BackColor = palette.Divider,
            };
            dividers.Add(divider);
            AddRow(layout, divider);
        }

        var label = Caption(name, sectionFont);
        label.Margin = new Padding(0, 0, 0, 6);
        AddRow(layout, label);
    }

    private void AddNote(TableLayoutPanel layout, string text)
    {
        var label = Caption(text, role: LabelRole.Muted);
        label.Margin = new Padding(0, 0, 0, 10);
        KeepWithin(layout, label);
        AddRow(layout, label);
    }

    private Label CreateStatus(string clientName)
    {
        var label = Caption(string.Empty, role: LabelRole.Muted);
        label.Visible = false;
        label.AccessibleName = $"{clientName} 查找状态";
        label.Margin = new Padding(70, 2, 0, 8);
        return label;
    }

    private bool UsesPresetModel => hasPresetModel && modelChoice.SelectedIndex == 0;

    private TextBox AddPath(TableLayoutPanel layout, string title, string name, string hint, string value,
        Func<string, string?> choose, string? discoveryClient = null, Label? status = null)
    {
        var row = new TableLayoutPanel
        {
            AutoSize = false,
            Height = 36,
            Dock = DockStyle.Top,
            ColumnCount = 5,
            RowCount = 1,
            Margin = new Padding(0, 0, 0, status is null ? 8 : 2),
            BackColor = palette.Background,
        };
        TrackBackground(row);
        row.ColumnStyles.Add(new ColumnStyle(SizeType.Absolute, 64));
        row.ColumnStyles.Add(new ColumnStyle(SizeType.Percent, 100));
        row.ColumnStyles.Add(new ColumnStyle(SizeType.AutoSize));
        row.ColumnStyles.Add(new ColumnStyle(SizeType.AutoSize));
        row.ColumnStyles.Add(new ColumnStyle(SizeType.AutoSize));
        row.RowStyles.Add(new RowStyle(SizeType.Percent, 100));

        var label = Caption(title);
        label.Anchor = AnchorStyles.Left;
        label.Margin = new Padding(0, 0, 6, 0);
        var field = new SetupField(palette)
        {
            Dock = DockStyle.Fill,
            Margin = new Padding(0, 0, 8, 0),
        };
        field.Input.AccessibleName = name;
        field.Input.PlaceholderText = hint;
        field.Input.Text = value;
        themedControls.Add(field);

        var browse = NewButton("选择…");
        browse.AccessibleName = $"选择{name}";
        browse.Anchor = AnchorStyles.Left;
        browse.Click += (_, _) =>
        {
            if (choose(field.Input.Text) is string selected)
                field.Input.Text = selected;
        };
        var clear = NewButton("清除");
        clear.AccessibleName = $"清除{name}";
        clear.Anchor = AnchorStyles.Left;
        clear.Margin = Padding.Empty;
        clear.Visible = field.Input.TextLength > 0;
        clear.Click += (_, _) =>
        {
            field.Input.Clear();
            field.Input.Focus();
        };
        field.Input.TextChanged += (_, _) =>
        {
            clear.Visible = field.Input.TextLength > 0;
            if (errorLabel is not null)
                errorLabel.Visible = false;
        };

        row.Controls.Add(label, 0, 0);
        row.Controls.Add(field, 1, 0);
        if (discoveryClient is not null)
        {
            var auto = NewButton("自动查找");
            auto.AccessibleName = $"自动查找{name}";
            auto.Anchor = AnchorStyles.Left;
            auto.Click += async (_, _) => await DiscoverAsync(title, discoveryClient, field.Input, auto);
            row.Controls.Add(auto, 2, 0);
        }
        row.Controls.Add(browse, 3, 0);
        row.Controls.Add(clear, 4, 0);
        AddRow(layout, row);
        if (status is not null)
        {
            AddRow(layout, status);
            KeepWithin(layout, status);
        }
        return field.Input;
    }

    private SetupButton NewButton(string text, bool primary = false)
    {
        var button = new SetupButton(text, palette, primary);
        themedControls.Add(button);
        return button;
    }

    private Label Caption(string text, Font? font = null, LabelRole role = LabelRole.Text)
    {
        var label = new Label
        {
            AutoSize = true,
            Text = text,
            UseMnemonic = false,
            BackColor = palette.Background,
            ForeColor = RoleColor(role),
        };
        if (font is not null)
            label.Font = font;
        labels.Add((label, role));
        backgroundControls.Add(label);
        return label;
    }

    private static void KeepWithin(TableLayoutPanel layout, Label label)
    {
        void Fit()
        {
            int width = layout.ClientSize.Width - label.Margin.Horizontal;
            if (width > 40)
                label.MaximumSize = new Size(width, 0);
        }
        layout.SizeChanged += (_, _) => Fit();
        Fit();
    }

    private void TrackBackground(Control control)
    {
        control.BackColor = palette.Background;
        backgroundControls.Add(control);
    }

    private Color RoleColor(LabelRole role) => role switch
    {
        LabelRole.Muted => palette.Muted,
        LabelRole.Accent => palette.Accent,
        _ => palette.Text,
    };

    private string? PickFolder(string title, string current, params string[] commonLocations)
    {
        string initial = IsLocalPath(current) && Directory.Exists(current) ? current : "";
        string documents = Environment.GetFolderPath(Environment.SpecialFolder.MyDocuments);
        if (initial.Length == 0 && IsLocalPath(documents))
        {
            initial = commonLocations.Select(name => Path.Combine(documents, name)).FirstOrDefault(Directory.Exists)
                ?? documents;
        }
        using var dialog = new FolderBrowserDialog
        {
            Description = title,
            UseDescriptionForTitle = true,
            ShowNewFolderButton = false,
            InitialDirectory = initial,
        };
        return dialog.ShowDialog(this) == DialogResult.OK ? dialog.SelectedPath : null;
    }

    private string? PickFile(string title, string filter, string current)
    {
        using var dialog = new OpenFileDialog
        {
            Title = title,
            Filter = filter,
            CheckFileExists = true,
            FileName = current,
        };
        return dialog.ShowDialog(this) == DialogResult.OK ? dialog.FileName : null;
    }

    private async Task DiscoverAsync(string clientName, string client, TextBox field, Button button)
    {
        if (accountDiscovery is null)
        {
            SetStatus(clientName, "自动查找不可用，请手动选择");
            return;
        }

        DialogResult consent = MessageBox.Show(this,
            "将检查默认客户端文件夹下的目录名和文件结构，以查找账号目录。\n\n"
            + "只查看目录名和结构，不打开、不读取聊天内容，也不修改任何文件。\n\n是否开始查找？",
            "自动查找账号目录", MessageBoxButtons.OKCancel, MessageBoxIcon.Question);
        if (consent != DialogResult.OK)
            return;

        AccountDiscovery discovery = accountDiscovery;
        button.Enabled = false;
        SetStatus(clientName, "正在查找…");
        try
        {
            IReadOnlyList<AccountCandidate> candidates = await Task.Run(() => discovery.Discover(client));
            if (candidates.Count == 1)
            {
                field.Text = candidates[0].Path;
                field.Focus();
                SetStatus(clientName, "已找到 1 个账号");
            }
            else if (candidates.Count > 1)
            {
                AccountCandidate? selected = ChooseAccount(candidates);
                if (selected is null)
                {
                    SetStatus(clientName, "未选择账号，请手动选择");
                    return;
                }
                field.Text = selected.Path;
                field.Focus();
                SetStatus(clientName, "已填入所选账号");
            }
            else
            {
                SetStatus(clientName, "未找到账号目录，请手动选择");
            }
        }
        catch (Exception)
        {
            // Never surface process output, discovered paths or account names.
            SetStatus(clientName, "自动查找失败，请手动选择");
        }
        finally
        {
            button.Enabled = true;
        }
    }

    private void SetStatus(string clientName, string message)
    {
        Label status = clientName == "QQ" ? qqStatus : wechatStatus;
        status.Text = $"{clientName}：{message}";
        status.Visible = true;
    }

    private AccountCandidate? ChooseAccount(IReadOnlyList<AccountCandidate> candidates)
    {
        using var dialog = new Form
        {
            Text = "选择账号目录",
            StartPosition = FormStartPosition.CenterParent,
            FormBorderStyle = FormBorderStyle.FixedDialog,
            MinimizeBox = false,
            MaximizeBox = false,
            ShowInTaskbar = false,
            ClientSize = new Size(560, 340),
            AutoScaleMode = AutoScaleMode.Dpi,
            Font = Font,
            BackColor = palette.Background,
            ForeColor = palette.Text,
        };
        dialog.HandleCreated += (_, _) => SetImmersiveDark(dialog.Handle, palette.IsDark);

        var layout = new TableLayoutPanel
        {
            Dock = DockStyle.Fill,
            ColumnCount = 1,
            RowCount = 3,
            Padding = new Padding(20),
            BackColor = palette.Background,
        };
        layout.ColumnStyles.Add(new ColumnStyle(SizeType.Percent, 100));
        layout.RowStyles.Add(new RowStyle(SizeType.AutoSize));
        layout.RowStyles.Add(new RowStyle(SizeType.Percent, 100));
        layout.RowStyles.Add(new RowStyle(SizeType.AutoSize));
        // Local to the dialog: the main window's Caption helper registers labels in
        // its theme lists, which would keep this instance after the dialog is disposed.
        var note = new Label
        {
            AutoSize = true,
            Text = "找到多个账号目录，请选择要使用的一个：",
            UseMnemonic = false,
            BackColor = palette.Background,
            ForeColor = palette.Muted,
            Margin = new Padding(0, 0, 0, 10),
        };
        layout.Controls.Add(note, 0, 0);

        var list = new ListBox
        {
            Dock = DockStyle.Fill,
            IntegralHeight = false,
            BorderStyle = BorderStyle.None,
            AccessibleName = "账号目录",
            BackColor = palette.Surface,
            ForeColor = palette.Text,
            Margin = Padding.Empty,
        };
        foreach (AccountCandidate candidate in candidates)
            list.Items.Add($"{candidate.Account}    {candidate.Path}");
        list.SelectedIndex = 0;
        var listPanel = new SetupBorderedPanel(palette, list)
        {
            Dock = DockStyle.Fill,
            Margin = Padding.Empty,
        };
        layout.Controls.Add(listPanel, 0, 1);

        var actions = new FlowLayoutPanel
        {
            Dock = DockStyle.Fill,
            AutoSize = true,
            WrapContents = false,
            FlowDirection = FlowDirection.RightToLeft,
            Margin = new Padding(0, 10, 0, 0),
            BackColor = palette.Background,
        };
        var select = new SetupButton("确定", palette, primary: true);
        select.DialogResult = DialogResult.OK;
        var cancel = new SetupButton("取消", palette, primary: false);
        cancel.DialogResult = DialogResult.Cancel;
        actions.Controls.Add(select);
        actions.Controls.Add(cancel);
        layout.Controls.Add(actions, 0, 2);
        dialog.Controls.Add(layout);
        dialog.AcceptButton = select;
        dialog.CancelButton = cancel;
        list.DoubleClick += (_, _) =>
        {
            if (list.SelectedIndex >= 0)
                dialog.DialogResult = DialogResult.OK;
        };

        // As with the main window, WinForms only scales a runtime-built dialog when
        // the 96-DPI design dimensions are applied after its controls exist.
        dialog.AutoScaleDimensions = new SizeF(96F, 96F);

        return dialog.ShowDialog(this) == DialogResult.OK && list.SelectedIndex >= 0
            ? candidates[list.SelectedIndex]
            : null;
    }

    private void Save()
    {
        string qq = qqDirectory.Text.Trim();
        string wechat = wechatDirectory.Text.Trim();
        if (qq.Length > 0)
        {
            string account = Path.GetFileName(Path.TrimEndingDirectorySeparator(qq));
            if (!IsLocalPath(qq) || !Directory.Exists(qq) || account.Length == 0 || !account.All(char.IsAsciiDigit))
            {
                ShowError("请选择存在的 QQ 数字账号文件夹。", qqDirectory);
                return;
            }
        }
        if (wechat.Length > 0 && (!IsLocalPath(wechat) || !Directory.Exists(wechat)))
        {
            ShowError("请选择存在的微信账号文件夹。", wechatDirectory);
            return;
        }

        string server = serverFile.Text.Trim();
        string weights = modelFile.Text.Trim();
        if (UsesPresetModel)
        {
            server = string.Empty;
            weights = string.Empty;
        }
        else if (modelEnabled.Checked)
        {
            if (!IsLocalPath(server) || !File.Exists(server) || !Path.GetExtension(server).Equals(".exe", StringComparison.OrdinalIgnoreCase))
            {
                ShowError("请选择本机的推理程序文件。", serverFile);
                return;
            }
            if (!IsLocalPath(weights) || !File.Exists(weights) || !Path.GetExtension(weights).Equals(".gguf", StringComparison.OrdinalIgnoreCase))
            {
                ShowError("请选择本机的 GGUF 模型文件。", modelFile);
                return;
            }
        }
        else if (!IsLocalPath(server) || !IsLocalPath(weights))
        {
            server = string.Empty;
            weights = string.Empty;
        }

        Settings = new SetupConfiguration(qq, wechat, modelEnabled.Checked, server, weights);
        DialogResult = DialogResult.OK;
    }

    private static bool IsLocalPath(string path) => Path.IsPathFullyQualified(path)
        && !path.StartsWith(@"\\", StringComparison.Ordinal) && !path.StartsWith("//", StringComparison.Ordinal);

    private void ShowError(string text, Control input)
    {
        errorLabel.Text = text;
        errorLabel.Visible = true;
        input.Focus();
    }

    protected override void OnHandleCreated(EventArgs e)
    {
        base.OnHandleCreated(e);
        ApplyWindowTheme();
    }

    protected override void OnShown(EventArgs e)
    {
        base.OnShown(e);
        ApplyWindowTheme();
    }

    protected override void WndProc(ref Message m)
    {
        base.WndProc(ref m);
        if (IsHandleCreated && m.Msg is WmSettingChange or WmSystemColorChange or WmThemeChanged or WmDpiChanged)
            ApplyWindowTheme();
        if (m.Msg == WmDpiChanged)
            ResetTextScroll();
    }

    // A TextBox keeps its pixel scroll offset across a DPI change. With a long
    // selected path the stale offset can leave the whole field looking empty.
    private void ResetTextScroll()
    {
        foreach (TextBox field in new[] { qqDirectory, wechatDirectory, serverFile, modelFile })
        {
            if (field.IsHandleCreated && field.TextLength > 0)
                field.Select(0, 0);
        }
    }

    private void ApplyWindowTheme()
    {
        SetupPalette next = SetupPalette.Read();
        palette = next;

        SuspendLayout();
        BackColor = next.Background;
        ForeColor = next.Text;
        foreach (Control control in backgroundControls)
            control.BackColor = next.Background;
        foreach ((Label label, LabelRole role) in labels)
            label.ForeColor = RoleColor(role);
        foreach (Panel divider in dividers)
            divider.BackColor = next.Divider;
        foreach (ISetupThemedControl control in themedControls)
            control.ApplyPalette(next);
        brandTitle.ForeColor = next.Text;
        ResumeLayout(true);

        ApplyTitleBarTheme(next.IsDark);
        UpdateWindowIcon(next);
        UpdateBrandMark(next);
        Invalidate(true);
    }

    private void ApplyTitleBarTheme(bool dark)
    {
        if (!IsHandleCreated)
            return;
        if (SetImmersiveDark(Handle, dark) && Visible)
            RedrawWindow(Handle, IntPtr.Zero, IntPtr.Zero, RedrawInvalidate | RedrawFrame);
    }

    private static bool SetImmersiveDark(IntPtr handle, bool dark)
    {
        int value = dark ? 1 : 0;
        try
        {
            return DwmSetWindowAttribute(handle, DwmUseImmersiveDarkMode, ref value, sizeof(int)) >= 0;
        }
        catch (Exception error) when (error is DllNotFoundException or EntryPointNotFoundException)
        {
            return false;
        }
    }

    private void UpdateWindowIcon(SetupPalette theme)
    {
        if (!IsHandleCreated)
            return;
        Icon? icon = LoadEmbeddedIcon(theme.IsDark ? DarkIconResource : LightIconResource, SmallIconSize());
        if (icon is null)
            return;
        Icon? previous = windowIcon;
        windowIcon = icon;
        Icon = icon;
        SendMessageW(Handle, WmSetIcon, (IntPtr)IconSmall, icon.Handle);
        previous?.Dispose();
    }

    private void UpdateBrandMark(SetupPalette theme)
    {
        int size = (int)Math.Round(34 * (DeviceDpi > 0 ? DeviceDpi : 96) / 96.0);
        using Icon? icon = LoadEmbeddedIcon(theme.IsDark ? DarkIconResource : LightIconResource, new Size(size, size));
        if (icon is null)
            return;

        var bitmap = new Bitmap(size, size);
        using (Graphics graphics = Graphics.FromImage(bitmap))
        {
            graphics.Clear(Color.Transparent);
            graphics.SmoothingMode = SmoothingMode.AntiAlias;
            graphics.InterpolationMode = InterpolationMode.HighQualityBicubic;
            graphics.PixelOffsetMode = PixelOffsetMode.HighQuality;
            graphics.DrawIcon(icon, new Rectangle(0, 0, size, size));
        }

        Image? previous = brandImage;
        brandImage = bitmap;
        brandMark.Image = bitmap;
        previous?.Dispose();
    }

    private Size SmallIconSize()
    {
        int dpi = DeviceDpi > 0 ? DeviceDpi : 96;
        try
        {
            int width = GetSystemMetricsForDpi(SmCxSmIcon, (uint)dpi);
            int height = GetSystemMetricsForDpi(SmCySmIcon, (uint)dpi);
            if (width > 0 && height > 0)
                return new Size(width, height);
        }
        catch (EntryPointNotFoundException)
        {
            // Older Windows versions use the system small icon metric.
        }
        return SystemInformation.SmallIconSize;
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

    protected override void Dispose(bool disposing)
    {
        if (disposing)
        {
            headingFont.Dispose();
            sectionFont.Dispose();
            brandMark.Image = null;
            brandImage?.Dispose();
            brandImage = null;
            windowIcon?.Dispose();
            windowIcon = null;
        }
        base.Dispose(disposing);
    }
}
