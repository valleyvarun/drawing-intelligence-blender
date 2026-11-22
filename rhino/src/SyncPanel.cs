using System;
using System.IO;
using System.Reflection;
using Eto.Drawing;
using Eto.Forms;

namespace DrawingIntelligence.RhinoLink
{
    // ----------------------------------------------------------------------
    // The panel: the logo, one button that plays and stops the sync, and a line of status
    // ----------------------------------------------------------------------
    [System.Runtime.InteropServices.Guid("03aaa0e5-507c-482d-a200-8571248751b4")]
    public class SyncPanel : Panel
    {
        private const int LogoSize = 112;
        private readonly PlayButton _button = new PlayButton();
        private readonly Label _status = new Label();

        public SyncPanel()
        {
            ImageView logo = new ImageView();
            logo.Image = Resources.Logo();
            logo.Size = new Size(LogoSize, LogoSize);

            _status.TextAlignment = TextAlignment.Center;
            _status.Wrap = WrapMode.Word;
            _status.TextColor = SystemColors.DisabledText;
            _status.Width = 200;

            StackLayout layout = new StackLayout();
            layout.Orientation = Orientation.Vertical;
            layout.HorizontalContentAlignment = HorizontalAlignment.Center;
            layout.Spacing = 18;
            layout.Padding = new Padding(16, 28, 16, 16);
            layout.Items.Add(logo);
            layout.Items.Add(_button);
            layout.Items.Add(_status);
            Content = layout;
            MinimumSize = new Size(180, 280);

            _button.Click += delegate { SyncSession.Instance.Toggle(); };
            SyncSession.Instance.Changed += OnSessionChanged;
            Refresh();
        }

        private void OnSessionChanged(object sender, EventArgs e)
        {
            Refresh();
        }

        private void Refresh()
        {
            SyncSession session = SyncSession.Instance;
            _button.Playing = session.State != SyncState.Stopped;
            _button.ToolTip = session.State == SyncState.Stopped
                ? "Start live sync to " + AppLocator.AppName
                : "Stop live sync";
            _status.Text = session.Status;
        }

        protected override void Dispose(bool disposing)
        {
            if (disposing) SyncSession.Instance.Changed -= OnSessionChanged;
            base.Dispose(disposing);
        }
    }

    // A round button: a triangle while stopped, a square while the sync runs.
    internal sealed class PlayButton : Drawable
    {
        private const int Diameter = 72;
        // The logo's purple, and a lighter one under the pointer.
        private static readonly Color Fill = Color.FromArgb(142, 36, 190);
        private static readonly Color Hover = Color.FromArgb(166, 66, 212);
        private static readonly Color Pressed = Color.FromArgb(112, 24, 152);
        private bool _playing;
        private bool _hover;
        private bool _pressed;

        public event EventHandler Click;

        public PlayButton()
        {
            Size = new Size(Diameter, Diameter);
            CanFocus = true;
            Cursor = Cursors.Pointer;
        }

        public bool Playing
        {
            get { return _playing; }
            set
            {
                if (_playing == value) return;
                _playing = value;
                Invalidate();
            }
        }

        protected override void OnPaint(PaintEventArgs e)
        {
            Graphics graphics = e.Graphics;
            graphics.AntiAlias = true;
            float size = Math.Min(Width, Height) - 2f;
            float left = (Width - size) / 2f;
            float top = (Height - size) / 2f;
            graphics.FillEllipse(_pressed ? Pressed : _hover ? Hover : Fill, left, top, size, size);
            float centerX = left + size / 2f;
            float centerY = top + size / 2f;
            if (_playing)
            {
                float half = size * 0.17f;
                graphics.FillRectangle(Colors.White, centerX - half, centerY - half, half * 2f, half * 2f);
            }
            else
            {
                // Shifted right a little, so the triangle looks centred in the circle.
                float reach = size * 0.21f;
                graphics.FillPolygon(Colors.White, new[]
                {
                    new PointF(centerX - reach * 0.72f, centerY - reach),
                    new PointF(centerX + reach * 1.08f, centerY),
                    new PointF(centerX - reach * 0.72f, centerY + reach)
                });
            }
        }

        protected override void OnMouseEnter(MouseEventArgs e)
        {
            _hover = true;
            Invalidate();
        }

        protected override void OnMouseLeave(MouseEventArgs e)
        {
            _hover = false;
            _pressed = false;
            Invalidate();
        }

        protected override void OnMouseDown(MouseEventArgs e)
        {
            if (e.Buttons != MouseButtons.Primary) return;
            _pressed = true;
            Invalidate();
            e.Handled = true;
        }

        protected override void OnMouseUp(MouseEventArgs e)
        {
            if (!_pressed) return;
            _pressed = false;
            Invalidate();
            e.Handled = true;
            Activate();
        }

        protected override void OnKeyDown(KeyEventArgs e)
        {
            if (e.Key != Keys.Space && e.Key != Keys.Enter) return;
            e.Handled = true;
            Activate();
        }

        private void Activate()
        {
            EventHandler click = Click;
            if (click != null) click(this, EventArgs.Empty);
        }
    }

    internal static class Resources
    {
        private const string Prefix = "DrawingIntelligence.RhinoLink.";

        private static Stream Open(string name)
        {
            Stream stream = Assembly.GetExecutingAssembly().GetManifestResourceStream(Prefix + name);
            if (stream == null) throw new InvalidOperationException("Missing embedded resource: " + name);
            return stream;
        }

        public static Bitmap Logo()
        {
            using (Stream stream = Open("app.png"))
            {
                return new Bitmap(stream);
            }
        }

        // The panel's tab icon.
        public static System.Drawing.Icon Icon()
        {
            using (Stream stream = Open("app.ico"))
            {
                return new System.Drawing.Icon(stream, 32, 32);
            }
        }
    }
}
