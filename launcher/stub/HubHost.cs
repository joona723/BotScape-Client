using System;
using System.Diagnostics;
using System.Drawing;
using System.IO;
using System.Windows.Forms;
using Microsoft.Web.WebView2.Core;
using Microsoft.Web.WebView2.WinForms;

namespace BotScape
{
    /// <summary>
    /// BotScape.exe --hub-host URL ROOT: the hub's own window (user-asked 2026-12-12: "can it be made so on first opening it
    /// shows the correct icon"). The hub used to open in an Edge --app window: Windows showed it as Edge (taskbar, Alt+Tab,
    /// the taskbar's menu) until a helper re-labelled it, seconds later or at best a moment later. Here the window is
    /// BotScape.exe's own, with the hub icon and the BotScape Hub app id before it's ever shown, and the page inside it
    /// runs on WebView2 (the same Edge engine, built into Windows 10/11).
    /// Exit code 3: no WebView2 runtime on this PC; the hub then opens the Edge window as before.
    /// </summary>
    internal static class HubHost
    {
        internal const int NoRuntime = 3;

        internal static int Run(string url, string root)
        {
            try { CoreWebView2Environment.GetAvailableBrowserVersionString(); }
            catch (Exception) { return NoRuntime; }
            Application.EnableVisualStyles();
            Application.SetCompatibleTextRenderingDefault(false);
            Application.Run(new HostForm(url, root));
            return 0;
        }

        private sealed class HostForm : Form
        {
            private readonly WebView2 _web = new WebView2 { Dock = DockStyle.Fill };
            private readonly string _url, _root, _placeFile;

            internal HostForm(string url, string root)
            {
                _url = url;
                _root = root;
                _placeFile = Path.Combine(root, "launcher", "hub-window-place.txt");
                Text = "BotScape Hub";   // the hub's focus_hub_window finds it by this title
                BackColor = Color.FromArgb(15, 17, 21);
                var ico = Path.Combine(root, "assets", "brand", "hub.ico");
                try { Icon = File.Exists(ico) ? new Icon(ico) : Icon.ExtractAssociatedIcon(Application.ExecutablePath); } catch { }
                StartPosition = FormStartPosition.Manual;
                var area = Screen.PrimaryScreen.WorkingArea;
                var size = new Size(Math.Min(1440, area.Width - 40), Math.Min(900, area.Height - 40));
                Bounds = new Rectangle(area.Left + (area.Width - size.Width) / 2, area.Top + (area.Height - size.Height) / 2, size.Width, size.Height);
                RestorePlace();
                Controls.Add(_web);
                Load += async (s, e) => await StartAsync();
                FormClosing += (s, e) => SavePlace();
            }

            /// <summary>The hub's app id, icon and relaunch command on the window before it's shown (HubWindow.Apply).</summary>
            protected override void OnHandleCreated(EventArgs e)
            {
                base.OnHandleCreated(e);
                var ico = Path.Combine(_root, "assets", "brand", "hub.ico");
                try { if (File.Exists(ico)) HubWindow.Apply(Handle, ico, Path.Combine(_root, "BotScape.exe")); }
                catch (Exception ex) { Debug.WriteLine(ex); }
                DarkTitleBar(Handle);
            }

            [System.Runtime.InteropServices.DllImport("dwmapi.dll")]
            private static extern int DwmSetWindowAttribute(IntPtr hwnd, int attr, ref int value, int size);

            /// <summary>
            /// The dark title bar the Edge window had (user-asked 2026-12-12: "make sure the hub top bar is the darker like it
            /// was"): Windows' dark mode for the caption (20 on Windows 10 20H1+ and 11, 19 before), and on Windows 11 the
            /// hub header's own colour (#161a20) with light text. Each call is ignored by a Windows that doesn't know it.
            /// </summary>
            private static void DarkTitleBar(IntPtr hwnd)
            {
                try
                {
                    int on = 1;
                    if (DwmSetWindowAttribute(hwnd, 20, ref on, 4) != 0) DwmSetWindowAttribute(hwnd, 19, ref on, 4);
                    int caption = 0x00201A16;   // COLORREF 0x00BBGGRR of #161a20
                    DwmSetWindowAttribute(hwnd, 35, ref caption, 4);
                    int text = 0x00E6E6E6;
                    DwmSetWindowAttribute(hwnd, 36, ref text, 4);
                }
                catch (Exception ex) { Debug.WriteLine(ex); }
            }

            private async System.Threading.Tasks.Task StartAsync()
            {
                try
                {
                    var data = Path.Combine(_root, ".hub-window");
                    var env = await CoreWebView2Environment.CreateAsync(null, data);
                    await _web.EnsureCoreWebView2Async(env);
                    var core = _web.CoreWebView2;
                    core.Settings.IsStatusBarEnabled = false;
                    core.Settings.IsPasswordAutosaveEnabled = false;
                    core.Settings.IsGeneralAutofillEnabled = false;
                    // Links that open a new window (the wiki lookup, zazuosu.com): the player's own browser.
                    core.NewWindowRequested += (s, e) =>
                    {
                        e.Handled = true;
                        OpenOutside(e.Uri);
                    };
                    // A link away from the hub inside the window: the player's browser too, the hub stays.
                    core.NavigationStarting += (s, e) =>
                    {
                        if (!e.Uri.StartsWith(_url.Substring(0, _url.IndexOf('/', 8) + 1), StringComparison.OrdinalIgnoreCase) &&
                            (e.Uri.StartsWith("http:", StringComparison.OrdinalIgnoreCase) || e.Uri.StartsWith("https:", StringComparison.OrdinalIgnoreCase)))
                        {
                            e.Cancel = true;
                            OpenOutside(e.Uri);
                        }
                    };
                    core.Navigate(_url);
                }
                catch (Exception ex)
                {
                    MessageBox.Show("Couldn't open the hub's window: " + ex.Message, "BotScape Hub", MessageBoxButtons.OK, MessageBoxIcon.Error);
                    Close();
                }
            }

            private static void OpenOutside(string uri)
            {
                try { Process.Start(new ProcessStartInfo(uri) { UseShellExecute = true }); } catch (Exception ex) { Debug.WriteLine(ex); }
            }

            /// <summary>Where the window was last (x y w h maximized), so it opens there again.</summary>
            private void RestorePlace()
            {
                try
                {
                    if (!File.Exists(_placeFile)) return;
                    var p = File.ReadAllText(_placeFile).Split(' ');
                    var r = new Rectangle(int.Parse(p[0]), int.Parse(p[1]), int.Parse(p[2]), int.Parse(p[3]));
                    foreach (var screen in Screen.AllScreens)
                        if (screen.WorkingArea.IntersectsWith(r) && r.Width >= 400 && r.Height >= 300)
                        {
                            Bounds = r;
                            if (p.Length > 4 && p[4] == "max") WindowState = FormWindowState.Maximized;
                            break;
                        }
                }
                catch { }
            }

            private void SavePlace()
            {
                try
                {
                    var r = WindowState == FormWindowState.Normal ? Bounds : RestoreBounds;
                    Directory.CreateDirectory(Path.GetDirectoryName(_placeFile));
                    File.WriteAllText(_placeFile, $"{r.X} {r.Y} {r.Width} {r.Height}" + (WindowState == FormWindowState.Maximized ? " max" : ""));
                }
                catch { }
            }
        }
    }
}
