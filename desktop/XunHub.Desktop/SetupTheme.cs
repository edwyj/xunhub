using System.ComponentModel;
using System.Drawing.Drawing2D;
using Microsoft.Win32;

namespace XunHub.Desktop;

internal interface ISetupThemedControl
{
    void ApplyPalette(SetupPalette palette);
}

/// <summary>
/// Colors mirror xunhub/web/brief-theme.css. The application theme
/// (HKCU ...\Themes\Personalize\AppsUseLightTheme) decides light or dark,
/// matching MainWindow.ReadThemePreference. High contrast keeps SystemColors.
/// </summary>
internal sealed record SetupPalette(
    bool IsDark,
    bool HighContrast,
    Color Background,
    Color Surface,
    Color Text,
    Color Muted,
    Color Accent,
    Color OnAccent,
    Color Divider,
    Color ControlEdge,
    Color AccentWash)
{
    private const string PersonalizeKey =
        @"HKEY_CURRENT_USER\Software\Microsoft\Windows\CurrentVersion\Themes\Personalize";

    public static SetupPalette Read()
    {
        if (SystemInformation.HighContrast)
        {
            return new SetupPalette(
                IsDark: false,
                HighContrast: true,
                Background: SystemColors.Window,
                Surface: SystemColors.Window,
                Text: SystemColors.WindowText,
                Muted: SystemColors.WindowText,
                Accent: SystemColors.Highlight,
                OnAccent: SystemColors.HighlightText,
                Divider: SystemColors.ControlDark,
                ControlEdge: SystemColors.WindowFrame,
                AccentWash: SystemColors.Highlight);
        }

        bool appDark = false;
        try
        {
            appDark = Registry.GetValue(PersonalizeKey, "AppsUseLightTheme", null) is 0;
        }
        catch (Exception error) when (error is System.Security.SecurityException
                                      or UnauthorizedAccessException or System.IO.IOException)
        {
            // Leave the wizard in its light palette if the setting cannot be read.
        }
        return appDark ? Dark : Light;
    }

    private static SetupPalette Light { get; } = new(
        IsDark: false,
        HighContrast: false,
        Background: Color.FromArgb(0xFA, 0xF8, 0xF5),
        Surface: Color.FromArgb(0xFF, 0xFD, 0xFB),
        Text: Color.FromArgb(0x21, 0x1E, 0x21),
        Muted: Color.FromArgb(0x63, 0x5D, 0x62),
        Accent: Color.FromArgb(0xA5, 0x33, 0x70),
        OnAccent: Color.White,
        Divider: Color.FromArgb(0xE3, 0xDD, 0xDF),
        ControlEdge: Color.FromArgb(0x8A, 0x7E, 0x85),
        AccentWash: Color.FromArgb(0xF1, 0xEB, 0xEE));

    private static SetupPalette Dark { get; } = new(
        IsDark: true,
        HighContrast: false,
        Background: Color.FromArgb(0x0C, 0x0C, 0x0E),
        Surface: Color.FromArgb(0x17, 0x15, 0x18),
        Text: Color.FromArgb(0xF2, 0xEB, 0xE9),
        Muted: Color.FromArgb(0xA7, 0xA0, 0xA5),
        Accent: Color.FromArgb(0xFF, 0x86, 0xC2),
        OnAccent: Color.FromArgb(0x21, 0x1E, 0x21),
        Divider: Color.FromArgb(0x28, 0x26, 0x29),
        ControlEdge: Color.FromArgb(0x70, 0x66, 0x6E),
        AccentWash: Color.FromArgb(0x25, 0x1C, 0x23));

    public Color PrimaryHover => HighContrast
        ? SystemColors.HotTrack
        : SetupDrawing.Blend(Accent, IsDark ? Color.White : Color.Black, 0.12);

    public Color PrimaryPressed => HighContrast
        ? SystemColors.Highlight
        : SetupDrawing.Blend(Accent, IsDark ? Color.White : Color.Black, 0.22);

    public Color SecondaryHover => HighContrast ? SystemColors.Control : AccentWash;

    public Color SecondaryPressed => HighContrast
        ? SystemColors.ControlDark
        : SetupDrawing.Blend(AccentWash, Text, 0.10);

    public Color DisabledText => HighContrast ? SystemColors.GrayText : Muted;

    public Color DisabledFill => HighContrast ? SystemColors.Control : Divider;
}

internal static class SetupDrawing
{
    public static Color Blend(Color from, Color to, double amount)
    {
        amount = Math.Clamp(amount, 0, 1);
        return Color.FromArgb(
            (int)Math.Round(from.A + (to.A - from.A) * amount),
            (int)Math.Round(from.R + (to.R - from.R) * amount),
            (int)Math.Round(from.G + (to.G - from.G) * amount),
            (int)Math.Round(from.B + (to.B - from.B) * amount));
    }

    public static int Scaled(Control control, int value)
    {
        int dpi = control.DeviceDpi > 0 ? control.DeviceDpi : 96;
        return Math.Max(1, (int)Math.Round(value * dpi / 96.0));
    }

    public static float Scaled(Control control, float value)
    {
        int dpi = control.DeviceDpi > 0 ? control.DeviceDpi : 96;
        return Math.Max(1f, (float)(value * dpi / 96.0));
    }

    public static GraphicsPath RoundedRectangle(RectangleF bounds, float radius)
    {
        var path = new GraphicsPath();
        float diameter = Math.Max(1f, Math.Min(radius * 2f, Math.Min(bounds.Width, bounds.Height)));
        var arc = new RectangleF(bounds.X, bounds.Y, diameter, diameter);
        path.AddArc(arc, 180, 90);
        arc.X = bounds.Right - diameter;
        path.AddArc(arc, 270, 90);
        arc.Y = bounds.Bottom - diameter;
        path.AddArc(arc, 0, 90);
        arc.X = bounds.X;
        path.AddArc(arc, 90, 90);
        path.CloseFigure();
        return path;
    }

    public static void FillRounded(Graphics graphics, RectangleF bounds, Color fill, Color border, float borderWidth, float radius)
    {
        using GraphicsPath path = RoundedRectangle(bounds, radius);
        using var brush = new SolidBrush(fill);
        graphics.FillPath(brush, path);
        if (borderWidth > 0)
        {
            using var pen = new Pen(border, borderWidth);
            graphics.DrawPath(pen, path);
        }
    }
}

internal sealed class SetupButton : Button, ISetupThemedControl
{
    private readonly bool primary;
    private SetupPalette palette;
    private bool hovering;
    private bool pressing;

    public SetupButton(string text, SetupPalette palette, bool primary)
    {
        this.palette = palette;
        this.primary = primary;
        Text = text;
        FlatStyle = FlatStyle.Flat;
        FlatAppearance.BorderSize = 0;
        AutoSize = true;
        AutoSizeMode = AutoSizeMode.GrowAndShrink;
        MinimumSize = new Size(72, 34);
        Padding = new Padding(14, 0, 14, 0);
        Margin = new Padding(0, 0, 8, 0);
        UseVisualStyleBackColor = false;
        Cursor = Cursors.Hand;
        BackColor = palette.Background;
        ForeColor = palette.Text;
        SetStyle(ControlStyles.UserPaint | ControlStyles.AllPaintingInWmPaint
                 | ControlStyles.OptimizedDoubleBuffer | ControlStyles.ResizeRedraw, true);
    }

    public void ApplyPalette(SetupPalette next)
    {
        palette = next;
        BackColor = next.Background;
        ForeColor = next.Text;
        Invalidate();
    }

    protected override void OnMouseEnter(EventArgs e)
    {
        hovering = true;
        Invalidate();
        base.OnMouseEnter(e);
    }

    protected override void OnMouseLeave(EventArgs e)
    {
        hovering = false;
        pressing = false;
        Invalidate();
        base.OnMouseLeave(e);
    }

    protected override void OnMouseDown(MouseEventArgs e)
    {
        if (e.Button == MouseButtons.Left)
        {
            pressing = true;
            Invalidate();
        }
        base.OnMouseDown(e);
    }

    protected override void OnMouseUp(MouseEventArgs e)
    {
        pressing = false;
        Invalidate();
        base.OnMouseUp(e);
    }

    protected override void OnEnabledChanged(EventArgs e)
    {
        Invalidate();
        base.OnEnabledChanged(e);
    }

    protected override void OnGotFocus(EventArgs e)
    {
        Invalidate();
        base.OnGotFocus(e);
    }

    protected override void OnLostFocus(EventArgs e)
    {
        Invalidate();
        base.OnLostFocus(e);
    }

    protected override void OnPaint(PaintEventArgs e)
    {
        Graphics graphics = e.Graphics;
        graphics.SmoothingMode = SmoothingMode.AntiAlias;
        var bounds = new RectangleF(0.5f, 0.5f, Math.Max(1, Width - 1), Math.Max(1, Height - 1));
        float radius = SetupDrawing.Scaled(this, 6f);

        Color fill;
        Color border;
        Color textColor;
        if (!Enabled)
        {
            fill = palette.DisabledFill;
            border = palette.Divider;
            textColor = palette.DisabledText;
        }
        else if (primary)
        {
            fill = pressing ? palette.PrimaryPressed : hovering ? palette.PrimaryHover : palette.Accent;
            border = fill;
            textColor = palette.OnAccent;
        }
        else
        {
            fill = pressing ? palette.SecondaryPressed : hovering ? palette.SecondaryHover : palette.Surface;
            border = hovering || pressing ? palette.Accent : palette.ControlEdge;
            textColor = hovering || pressing ? palette.Accent : palette.Text;
        }

        SetupDrawing.FillRounded(graphics, bounds, fill, border, SetupDrawing.Scaled(this, 1f), radius);
        var textBounds = Rectangle.Round(bounds);
        TextRenderer.DrawText(graphics, Text, Font, textBounds, textColor,
            TextFormatFlags.HorizontalCenter | TextFormatFlags.VerticalCenter
            | TextFormatFlags.NoPrefix | TextFormatFlags.SingleLine);

        if (Focused && ShowFocusCues)
        {
            var focus = Rectangle.Inflate(textBounds,
                -SetupDrawing.Scaled(this, 4), -SetupDrawing.Scaled(this, 4));
            ControlPaint.DrawFocusRectangle(graphics, focus,
                palette.HighContrast ? SystemColors.ControlText : textColor, fill);
        }
    }
}

internal sealed class SetupField : Panel, ISetupThemedControl
{
    private SetupPalette palette;
    private bool focused;

    public SetupField(SetupPalette palette)
    {
        this.palette = palette;
        DoubleBuffered = true;
        BackColor = palette.Background;
        Margin = Padding.Empty;
        Input = new TextBox
        {
            BorderStyle = BorderStyle.None,
            BackColor = palette.Surface,
            ForeColor = palette.Text,
        };
        Input.GotFocus += (_, _) =>
        {
            focused = true;
            Invalidate();
        };
        Input.LostFocus += (_, _) =>
        {
            focused = false;
            Invalidate();
        };
        Controls.Add(Input);
    }

    public TextBox Input { get; }

    public void ApplyPalette(SetupPalette next)
    {
        palette = next;
        BackColor = next.Background;
        Input.BackColor = next.Surface;
        Input.ForeColor = next.Text;
        Invalidate();
    }

    protected override void OnMouseDown(MouseEventArgs e)
    {
        base.OnMouseDown(e);
        Input.Focus();
    }

    protected override void OnPaint(PaintEventArgs e)
    {
        Graphics graphics = e.Graphics;
        graphics.SmoothingMode = SmoothingMode.AntiAlias;
        var bounds = new RectangleF(0.5f, 0.5f, Math.Max(1, Width - 1), Math.Max(1, Height - 1));
        SetupDrawing.FillRounded(
            graphics,
            bounds,
            palette.Surface,
            focused ? palette.Accent : palette.ControlEdge,
            SetupDrawing.Scaled(this, focused ? 1.5f : 1f),
            SetupDrawing.Scaled(this, 5f));
    }

    protected override void OnLayout(LayoutEventArgs e)
    {
        base.OnLayout(e);
        int inset = SetupDrawing.Scaled(this, 10);
        int height = Input.PreferredHeight;
        int top = Math.Max(SetupDrawing.Scaled(this, 2), (ClientSize.Height - height) / 2);
        Input.SetBounds(inset, top, Math.Max(1, ClientSize.Width - inset * 2), height);
    }
}

internal sealed class SetupCheckBox : CheckBox, ISetupThemedControl
{
    private SetupPalette palette;
    private bool hovering;

    public SetupCheckBox(SetupPalette palette)
    {
        this.palette = palette;
        AutoSize = true;
        FlatStyle = FlatStyle.Flat;
        Cursor = Cursors.Hand;
        BackColor = palette.Background;
        ForeColor = palette.Text;
        SetStyle(ControlStyles.UserPaint | ControlStyles.AllPaintingInWmPaint
                 | ControlStyles.OptimizedDoubleBuffer | ControlStyles.ResizeRedraw, true);
    }

    public void ApplyPalette(SetupPalette next)
    {
        palette = next;
        BackColor = next.Background;
        ForeColor = next.Text;
        Invalidate();
    }

    public override Size GetPreferredSize(Size proposedSize)
    {
        Size textSize = TextRenderer.MeasureText(Text, Font, new Size(int.MaxValue, int.MaxValue),
            TextFormatFlags.NoPrefix | TextFormatFlags.SingleLine);
        int box = SetupDrawing.Scaled(this, 18);
        int gap = SetupDrawing.Scaled(this, 9);
        return new Size(
            box + gap + textSize.Width + SetupDrawing.Scaled(this, 2),
            Math.Max(box, textSize.Height) + SetupDrawing.Scaled(this, 6));
    }

    protected override void OnMouseEnter(EventArgs e)
    {
        hovering = true;
        Invalidate();
        base.OnMouseEnter(e);
    }

    protected override void OnMouseLeave(EventArgs e)
    {
        hovering = false;
        Invalidate();
        base.OnMouseLeave(e);
    }

    protected override void OnGotFocus(EventArgs e)
    {
        Invalidate();
        base.OnGotFocus(e);
    }

    protected override void OnLostFocus(EventArgs e)
    {
        Invalidate();
        base.OnLostFocus(e);
    }

    protected override void OnPaint(PaintEventArgs e)
    {
        Graphics graphics = e.Graphics;
        graphics.Clear(BackColor);
        graphics.SmoothingMode = SmoothingMode.AntiAlias;

        int boxSize = SetupDrawing.Scaled(this, 18);
        int gap = SetupDrawing.Scaled(this, 9);
        int top = Math.Max(0, (Height - boxSize) / 2);
        var boxBounds = new RectangleF(0.5f, top + 0.5f, boxSize - 1f, boxSize - 1f);
        bool enabled = Enabled;
        Color boxFill = !enabled
            ? palette.DisabledFill
            : Checked ? palette.Accent : palette.Surface;
        Color boxEdge = !enabled
            ? palette.Divider
            : Checked || hovering || Focused ? palette.Accent : palette.ControlEdge;
        SetupDrawing.FillRounded(graphics, boxBounds, boxFill, boxEdge,
            SetupDrawing.Scaled(this, 1f), SetupDrawing.Scaled(this, 4f));

        if (Checked)
        {
            using var pen = new Pen(enabled ? palette.OnAccent : palette.DisabledText,
                SetupDrawing.Scaled(this, 2f))
            {
                StartCap = LineCap.Round,
                EndCap = LineCap.Round,
                LineJoin = LineJoin.Round,
            };
            float left = boxBounds.X + boxSize * 0.24f;
            float middleX = boxBounds.X + boxSize * 0.44f;
            float right = boxBounds.X + boxSize * 0.76f;
            float upper = boxBounds.Y + boxSize * 0.50f;
            float lower = boxBounds.Y + boxSize * 0.70f;
            graphics.DrawLines(pen, new[]
            {
                new PointF(left, upper),
                new PointF(middleX, lower),
                new PointF(right, boxBounds.Y + boxSize * 0.30f),
            });
        }

        if (Focused && ShowFocusCues)
        {
            var focus = Rectangle.Inflate(Rectangle.Round(boxBounds),
                SetupDrawing.Scaled(this, 2), SetupDrawing.Scaled(this, 2));
            ControlPaint.DrawFocusRectangle(graphics, focus,
                palette.HighContrast ? SystemColors.ControlText : palette.Text, BackColor);
        }

        var textBounds = new Rectangle(boxSize + gap, 0, Math.Max(1, Width - boxSize - gap), Height);
        TextRenderer.DrawText(graphics, Text, Font, textBounds,
            enabled ? palette.Text : palette.DisabledText,
            TextFormatFlags.Left | TextFormatFlags.VerticalCenter
            | TextFormatFlags.NoPrefix | TextFormatFlags.SingleLine);
    }
}

internal sealed class SetupComboBox : Control, ISetupThemedControl
{
    private readonly List<string> items = new();
    private SetupPalette palette;
    private int selectedIndex = -1;
    private bool focused;
    private bool dropDownOpen;

    public SetupComboBox(SetupPalette palette)
    {
        this.palette = palette;
        Height = 36;
        MinimumSize = new Size(0, 36);
        TabStop = true;
        Cursor = Cursors.Hand;
        AccessibleRole = AccessibleRole.ComboBox;
        BackColor = palette.Surface;
        ForeColor = palette.Text;
        SetStyle(ControlStyles.UserPaint | ControlStyles.AllPaintingInWmPaint
                 | ControlStyles.OptimizedDoubleBuffer | ControlStyles.ResizeRedraw
                 | ControlStyles.Selectable, true);
    }

    public IReadOnlyList<string> Items => items;

    public event EventHandler? SelectedIndexChanged;

    [DesignerSerializationVisibility(DesignerSerializationVisibility.Hidden)]
    public int SelectedIndex
    {
        get => selectedIndex;
        set
        {
            int next = value < 0 || items.Count == 0 ? -1 : Math.Min(value, items.Count - 1);
            if (next == selectedIndex)
                return;
            selectedIndex = next;
            Invalidate();
            SelectedIndexChanged?.Invoke(this, EventArgs.Empty);
        }
    }

    public void AddItem(string text)
    {
        items.Add(text);
        Invalidate();
    }

    public void ApplyPalette(SetupPalette next)
    {
        palette = next;
        BackColor = next.Surface;
        ForeColor = next.Text;
        Invalidate();
    }

    protected override void OnGotFocus(EventArgs e)
    {
        focused = true;
        Invalidate();
        base.OnGotFocus(e);
    }

    protected override void OnLostFocus(EventArgs e)
    {
        focused = false;
        Invalidate();
        base.OnLostFocus(e);
    }

    protected override void OnEnabledChanged(EventArgs e)
    {
        Invalidate();
        base.OnEnabledChanged(e);
    }

    protected override bool IsInputKey(Keys keyData) =>
        keyData is Keys.Up or Keys.Down or Keys.Home or Keys.End || base.IsInputKey(keyData);

    protected override void OnMouseDown(MouseEventArgs e)
    {
        base.OnMouseDown(e);
        if (!Enabled)
            return;
        Focus();
        OpenDropDown();
    }

    protected override void OnKeyDown(KeyEventArgs e)
    {
        if (Enabled)
        {
            switch (e.KeyCode)
            {
                case Keys.Up when e.Alt:
                    OpenDropDown();
                    e.Handled = true;
                    break;
                case Keys.Up:
                    SelectedIndex = Math.Max(0, selectedIndex - 1);
                    e.Handled = true;
                    break;
                case Keys.Down when e.Alt:
                    OpenDropDown();
                    e.Handled = true;
                    break;
                case Keys.Down:
                    SelectedIndex = Math.Min(items.Count - 1, selectedIndex + 1);
                    e.Handled = true;
                    break;
                case Keys.Home:
                    SelectedIndex = 0;
                    e.Handled = true;
                    break;
                case Keys.End:
                    SelectedIndex = items.Count - 1;
                    e.Handled = true;
                    break;
            }
        }
        base.OnKeyDown(e);
    }

    protected override void OnPaint(PaintEventArgs e)
    {
        Graphics graphics = e.Graphics;
        graphics.SmoothingMode = SmoothingMode.AntiAlias;
        var bounds = new RectangleF(0.5f, 0.5f, Math.Max(1, Width - 1), Math.Max(1, Height - 1));
        Color border = !Enabled
            ? palette.Divider
            : focused || dropDownOpen ? palette.Accent : palette.ControlEdge;
        SetupDrawing.FillRounded(graphics, bounds, Enabled ? palette.Surface : palette.DisabledFill,
            border, SetupDrawing.Scaled(this, focused ? 1.5f : 1f), SetupDrawing.Scaled(this, 5f));

        int inset = SetupDrawing.Scaled(this, 10);
        int arrowSize = SetupDrawing.Scaled(this, 7);
        int arrowX = Width - SetupDrawing.Scaled(this, 16);
        float centerY = Height / 2f;
        using (var pen = new Pen(Enabled ? palette.Muted : palette.DisabledText,
                   SetupDrawing.Scaled(this, 1.5f))
               {
                   StartCap = LineCap.Round,
                   EndCap = LineCap.Round,
                   LineJoin = LineJoin.Round,
               })
        {
            graphics.DrawLines(pen, new[]
            {
                new PointF(arrowX - arrowSize, centerY - arrowSize / 2f),
                new PointF(arrowX, centerY + arrowSize / 2f),
                new PointF(arrowX + arrowSize, centerY - arrowSize / 2f),
            });
        }

        string text = selectedIndex >= 0 && selectedIndex < items.Count ? items[selectedIndex] : string.Empty;
        var textBounds = new Rectangle(inset, 0,
            Math.Max(1, arrowX - arrowSize - inset - SetupDrawing.Scaled(this, 6)), Height);
        TextRenderer.DrawText(graphics, text, Font, textBounds,
            Enabled ? palette.Text : palette.DisabledText,
            TextFormatFlags.Left | TextFormatFlags.VerticalCenter
            | TextFormatFlags.NoPrefix | TextFormatFlags.EndEllipsis | TextFormatFlags.SingleLine);

        if (Focused && ShowFocusCues)
        {
            ControlPaint.DrawFocusRectangle(graphics,
                Rectangle.Inflate(Rectangle.Round(bounds), -SetupDrawing.Scaled(this, 3), -SetupDrawing.Scaled(this, 3)),
                palette.HighContrast ? SystemColors.ControlText : palette.Text,
                Enabled ? palette.Surface : palette.DisabledFill);
        }
    }

    private void OpenDropDown()
    {
        if (dropDownOpen || items.Count == 0 || !IsHandleCreated)
            return;

        var menu = new ContextMenuStrip
        {
            Font = Font,
            BackColor = palette.Surface,
            ForeColor = palette.Text,
            ShowImageMargin = false,
            ShowCheckMargin = false,
            MinimumSize = new Size(Width, 0),
            Renderer = new ToolStripProfessionalRenderer(new SetupColorTable(palette))
            {
                RoundedEdges = false,
            },
        };
        for (int index = 0; index < items.Count; index++)
        {
            int selected = index;
            var item = new ToolStripMenuItem(items[index])
            {
                ForeColor = palette.Text,
                Font = Font,
                Padding = new Padding(SetupDrawing.Scaled(this, 8), SetupDrawing.Scaled(this, 4),
                    SetupDrawing.Scaled(this, 8), SetupDrawing.Scaled(this, 4)),
            };
            item.Click += (_, _) => SelectedIndex = selected;
            menu.Items.Add(item);
        }

        dropDownOpen = true;
        menu.Closed += (_, _) =>
        {
            dropDownOpen = false;
            menu.Dispose();
            if (!IsDisposed && IsHandleCreated)
                Focus();
        };
        menu.Show(this, new Point(0, Height));
    }

    private sealed class SetupColorTable(SetupPalette palette) : ProfessionalColorTable
    {
        public override Color ToolStripDropDownBackground => palette.Surface;
        public override Color MenuBorder => palette.ControlEdge;
        public override Color MenuItemBorder => palette.Accent;
        public override Color MenuItemSelected => palette.AccentWash;
        public override Color MenuItemSelectedGradientBegin => palette.AccentWash;
        public override Color MenuItemSelectedGradientEnd => palette.AccentWash;
        public override Color ImageMarginGradientBegin => palette.Surface;
        public override Color ImageMarginGradientMiddle => palette.Surface;
        public override Color ImageMarginGradientEnd => palette.Surface;
        public override Color SeparatorDark => palette.Divider;
        public override Color SeparatorLight => palette.Divider;
    }
}

/// <summary>Thin themed border for a child control such as the account list.</summary>
internal sealed class SetupBorderedPanel : Panel, ISetupThemedControl
{
    private readonly Control content;
    private SetupPalette palette;

    public SetupBorderedPanel(SetupPalette palette, Control content)
    {
        this.palette = palette;
        this.content = content;
        DoubleBuffered = true;
        BackColor = palette.Background;
        Padding = new Padding(SetupDrawing.Scaled(this, 1));
        content.Dock = DockStyle.Fill;
        content.BackColor = palette.Surface;
        content.ForeColor = palette.Text;
        Controls.Add(content);
    }

    public void ApplyPalette(SetupPalette next)
    {
        palette = next;
        BackColor = next.Background;
        content.BackColor = next.Surface;
        content.ForeColor = next.Text;
        Invalidate();
    }

    protected override void OnPaint(PaintEventArgs e)
    {
        Graphics graphics = e.Graphics;
        graphics.SmoothingMode = SmoothingMode.AntiAlias;
        var bounds = new RectangleF(0.5f, 0.5f, Math.Max(1, Width - 1), Math.Max(1, Height - 1));
        SetupDrawing.FillRounded(graphics, bounds, palette.Surface, palette.ControlEdge,
            SetupDrawing.Scaled(this, 1f), SetupDrawing.Scaled(this, 5f));
    }
}
