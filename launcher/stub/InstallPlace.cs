using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.Drawing;
using System.IO;
using System.Linq;
using System.Windows.Forms;
using Microsoft.Win32;

namespace BotScape
{
    /// <summary>
    /// Where Bot Scape lives (user-asked 2026-12-12: "can the .exe be set so it doesn't flood the folder where it's opened",
    /// "it creates its own folder and the user can set it up where he wants it"). BotScape.exe installs the hub next to
    /// itself, so started from Downloads it filled Downloads with LAUNCHER.pyw, launcher\, sdk\, scripts\ and .bat files.
    /// Now, started anywhere that isn't a Bot Scape folder yet, it asks where to install (its own BotScape folder,
    /// %LOCALAPPDATA%\Programs\BotScape by default: no admin rights needed, and the hub writes its updates, settings, logs
    /// and the player's scripts there all the time, which Program Files only allows as administrator), copies itself
    /// there and starts from there. An existing install (the hub's files already next to the exe) stays where it is.
    /// </summary>
    internal static class InstallPlace
    {
        private const string Marker = "botscape-install.txt";
        private const string RegKey = @"Software\BotScape";

        internal static string DefaultFolder =>
            Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData), "Programs", "BotScape");

        /// <summary>A folder Bot Scape already lives in: the hub's files, the updater's own files, or our marker.</summary>
        private static bool IsInstall(string folder) =>
            new[] { Marker, "installed.json", "version.txt", "LAUNCHER.pyw" }.Any(f => File.Exists(Path.Combine(folder, f))) ||
            Directory.Exists(Path.Combine(folder, "rsmod"));

        /// <summary>
        /// True when this exe handed over to the installed one (or the player cancelled): Main returns. False: carry on
        /// here, this folder is the install.
        /// </summary>
        internal static bool HandOver(string[] args)
        {
            var here = Program.Root.TrimEnd(Path.DirectorySeparatorChar);
            // An install loose in Downloads, the Desktop, Documents or a drive's root (an older BotScape.exe installed next
            // to itself) is moved into its own folder: the user's first try of this exe ran in a Downloads that held the
            // old files, counted as an install and never asked (2026-12-12).
            var loose = IsInstall(here) && IsLooseFolder(here) && !args.Contains("--update-only");
            if (IsInstall(here) && !loose) return false;
            // Installed before (this is the downloaded copy started again): open that one.
            var saved = Saved();
            if (!loose && saved != null && !Same(saved, here) && File.Exists(Path.Combine(saved, "BotScape.exe")))
                return Start(Path.Combine(saved, "BotScape.exe"), args);
            using (var form = new ChooseForm(DefaultFolder, loose ? here : null))
            {
                if (form.ShowDialog() != DialogResult.OK) return true;
                return Start(Path.Combine(form.Folder, "BotScape.exe"), args);
            }
        }

        /// <summary>A folder that holds other things too: Downloads, the Desktop, Documents, the user folder, a drive's root.</summary>
        private static bool IsLooseFolder(string folder)
        {
            var profile = Environment.GetFolderPath(Environment.SpecialFolder.UserProfile);
            var shared = new[]
            {
                Path.Combine(profile, "Downloads"), profile,
                Environment.GetFolderPath(Environment.SpecialFolder.DesktopDirectory),
                Environment.GetFolderPath(Environment.SpecialFolder.MyDocuments),
            };
            return shared.Any(f => f.Length > 0 && Same(f, folder)) || Same(Path.GetPathRoot(folder) ?? "", folder);
        }

        /// <summary>The top-level names Bot Scape puts in its folder (the download's, the hub's own data folders) plus what
        /// installed.json lists and the old download's backup copies: only these are moved out of a loose folder.</summary>
        private static string[] OwnEntries(string folder)
        {
            var names = new HashSet<string>(StringComparer.OrdinalIgnoreCase)
            {
                "LAUNCHER.pyw", "launcher", "sdk", "scripts", "bots", "tools", "runtime", "assets", "Open-HUB.bat",
                "Open-RuneLite.bat", "STOP-ALL.bat", "CLIENT.bat", "installed.json", "version.txt", ".launcher-window",
                "BotScape.exe.config", Marker, ".hub-window", "Microsoft.Web.WebView2.Core.dll",
                "Microsoft.Web.WebView2.WinForms.dll", "runtimes",
            };
            try
            {
                var record = Path.Combine(folder, "installed.json");
                if (File.Exists(record))
                {
                    var list = new System.Web.Script.Serialization.JavaScriptSerializer { MaxJsonLength = int.MaxValue }
                        .Deserialize<Dictionary<string, string>>(File.ReadAllText(record));
                    foreach (var path in list.Keys) names.Add(path.Split('/')[0]);
                }
            }
            catch { }
            var backup = new System.Text.RegularExpressions.Regex(@"(?i)^(LAUNCHER\.pyw|manifest|version\.txt).*(backup|\.bak)");
            foreach (var f in Directory.GetFiles(folder))
                if (backup.IsMatch(Path.GetFileName(f))) names.Add(Path.GetFileName(f));
            names.Remove("BotScape.exe");   // this running exe: copied, never moved
            return names.Where(n => File.Exists(Path.Combine(folder, n)) || Directory.Exists(Path.Combine(folder, n))).ToArray();
        }

        /// <summary>Moves [from] to [to] (a file or a folder, merged into what's there, across drives too).</summary>
        private static void MoveInto(string from, string to)
        {
            if (File.Exists(from))
            {
                Directory.CreateDirectory(Path.GetDirectoryName(to));
                if (File.Exists(to)) File.Delete(to);
                if (string.Equals(Path.GetPathRoot(from), Path.GetPathRoot(to), StringComparison.OrdinalIgnoreCase)) File.Move(from, to);
                else { File.Copy(from, to); File.Delete(from); }
                return;
            }
            if (!Directory.Exists(to) && string.Equals(Path.GetPathRoot(from), Path.GetPathRoot(to), StringComparison.OrdinalIgnoreCase))
            {
                Directory.Move(from, to);
                return;
            }
            Directory.CreateDirectory(to);
            foreach (var entry in Directory.GetFileSystemEntries(from)) MoveInto(entry, Path.Combine(to, Path.GetFileName(entry)));
            Directory.Delete(from, false);
        }

        /// <summary>Moves Bot Scape's own files from a loose folder into [folder]. Null when done, else what to tell.</summary>
        internal static string MoveFrom(string loose, string folder)
        {
            try
            {
                foreach (var name in OwnEntries(loose)) MoveInto(Path.Combine(loose, name), Path.Combine(folder, name));
                return null;
            }
            catch (Exception ex) when (ex is IOException || ex is UnauthorizedAccessException)
            {
                return "Some files are in use: close BotScape Hub and the game client, then press Install again. (" + ex.Message + ")";
            }
        }

        private static bool Same(string a, string b) =>
            string.Equals(Path.GetFullPath(a).TrimEnd('\\'), Path.GetFullPath(b).TrimEnd('\\'), StringComparison.OrdinalIgnoreCase);

        private static string Saved()
        {
            try
            {
                using (var key = Registry.CurrentUser.OpenSubKey(RegKey))
                    return key?.GetValue("InstallDir") as string;
            }
            catch { return null; }
        }

        private static void Save(string folder)
        {
            try
            {
                using (var key = Registry.CurrentUser.CreateSubKey(RegKey))
                    key?.SetValue("InstallDir", folder);
            }
            catch { }
        }

        /// <summary>Makes [folder] the install: the marker (a write test too), this exe and its config. Null when it
        /// worked, else what to tell the player.</summary>
        internal static string Install(string folder)
        {
            try
            {
                Directory.CreateDirectory(folder);
                File.WriteAllText(Path.Combine(folder, Marker), "Bot Scape lives in this folder: BotScape.exe updates it." + Environment.NewLine);
            }
            catch (Exception ex) when (ex is UnauthorizedAccessException || ex is IOException || ex is NotSupportedException || ex is ArgumentException)
            {
                return "Windows won't let Bot Scape write in that folder (Program Files needs administrator rights). " +
                       "Please pick another folder.";
            }
            try
            {
                var me = Application.ExecutablePath;
                File.Copy(me, Path.Combine(folder, "BotScape.exe"), true);
                if (File.Exists(me + ".config")) File.Copy(me + ".config", Path.Combine(folder, "BotScape.exe.config"), true);
            }
            catch (Exception ex)
            {
                return "Couldn't copy BotScape.exe there: " + ex.Message;
            }
            Save(folder);
            return null;
        }

        /// <summary>"BotScape Hub.lnk" in [folder] pointing at the installed exe (the installed exe's RefreshShortcuts then
        /// gives it the hub icon and app id, as it does for every shortcut to it).</summary>
        internal static void MakeShortcut(string folder, string exe)
        {
            object shell = null, link = null;
            try
            {
                Directory.CreateDirectory(folder);
                shell = Activator.CreateInstance(Type.GetTypeFromProgID("WScript.Shell"));
                link = shell.GetType().InvokeMember("CreateShortcut", System.Reflection.BindingFlags.InvokeMethod, null, shell,
                    new object[] { Path.Combine(folder, "BotScape Hub.lnk") });
                void Set(string name, object value) =>
                    link.GetType().InvokeMember(name, System.Reflection.BindingFlags.SetProperty, null, link, new[] { value });
                Set("TargetPath", exe);
                Set("WorkingDirectory", Path.GetDirectoryName(exe));
                Set("IconLocation", exe + ",0");
                Set("Description", "BotScape Hub");
                link.GetType().InvokeMember("Save", System.Reflection.BindingFlags.InvokeMethod, null, link, null);
            }
            catch (Exception ex) { Debug.WriteLine(ex); }
            finally
            {
                if (link != null) System.Runtime.InteropServices.Marshal.FinalReleaseComObject(link);
                if (shell != null) System.Runtime.InteropServices.Marshal.FinalReleaseComObject(shell);
            }
        }

        private static bool Start(string exe, string[] args)
        {
            try
            {
                Process.Start(new ProcessStartInfo(exe, string.Join(" ", args.Select(a => a.Contains(" ") ? "\"" + a + "\"" : a)))
                    { WorkingDirectory = Path.GetDirectoryName(exe), UseShellExecute = false });
            }
            catch (Exception ex)
            {
                MessageBox.Show("Couldn't start Bot Scape from " + exe + ": " + ex.Message, "BotScape Hub", MessageBoxButtons.OK, MessageBoxIcon.Error);
            }
            return true;
        }

        /// <summary>The first-start window: where to install, with Browse.</summary>
        private sealed class ChooseForm : Form
        {
            private readonly TextBox _path = new TextBox();
            private readonly Label _error = new Label();
            private readonly CheckBox _desktop = new CheckBox { Text = "Desktop shortcut", Checked = true, AutoSize = true };
            private readonly CheckBox _startMenu = new CheckBox { Text = "Start menu shortcut", Checked = true, AutoSize = true };
            internal string Folder { get; private set; }

            private readonly string _moveFrom;

            internal ChooseForm(string suggested, string moveFrom)
            {
                _moveFrom = moveFrom;
                Text = "Install BotScape Hub";
                FormBorderStyle = FormBorderStyle.FixedSingle;
                MaximizeBox = false;
                MinimizeBox = false;
                StartPosition = FormStartPosition.CenterScreen;
                ClientSize = new Size(480, 236);
                BackColor = Color.FromArgb(15, 17, 21);
                ForeColor = Color.FromArgb(230, 230, 230);
                try { Icon = Icon.ExtractAssociatedIcon(typeof(Program).Assembly.Location); } catch { }
                var title = new Label
                {
                    Text = "Where should Bot Scape be installed?", Location = new Point(92, 22), AutoSize = true,
                    Font = new Font("Segoe UI", 12, FontStyle.Bold), ForeColor = Color.FromArgb(232, 179, 57),
                };
                var info = new Label
                {
                    Text = moveFrom == null
                        ? "Bot Scape gets its own folder there; the hub keeps its updates, settings and your scripts in it."
                        : "Bot Scape's files are loose in " + moveFrom + ". They move into their own folder (your scripts and settings too).",
                    Location = new Point(92, 50), Size = new Size(370, 34), ForeColor = Color.FromArgb(160, 166, 176),
                };
                // The Bot Scape logo (user-asked 2026-12-12), built into the exe.
                var logo = new PictureBox { Size = new Size(60, 60), Location = new Point(20, 18), SizeMode = PictureBoxSizeMode.Zoom };
                try
                {
                    using (var stream = typeof(InstallPlace).Assembly.GetManifestResourceStream("logo.png"))
                        if (stream != null) logo.Image = new Bitmap(Image.FromStream(stream));
                }
                catch { }
                _path.Location = new Point(20, 98);
                _path.Size = new Size(350, 24);
                _path.Text = suggested;
                var browse = new Button { Text = "Browse…", Location = new Point(380, 96), Size = new Size(80, 26), FlatStyle = FlatStyle.System };
                browse.Click += (s, e) =>
                {
                    using (var dialog = new FolderBrowserDialog { Description = "Pick a folder: Bot Scape makes its own BotScape folder in it.", ShowNewFolderButton = true })
                    {
                        if (dialog.ShowDialog(this) == DialogResult.OK) _path.Text = Path.Combine(dialog.SelectedPath, "BotScape");
                    }
                };
                // Shortcuts on by default (user-asked 2026-12-12: "add shortcut as default").
                _desktop.Location = new Point(20, 132);
                _startMenu.Location = new Point(170, 132);
                _error.Location = new Point(20, 158);
                _error.Size = new Size(440, 34);
                _error.ForeColor = Color.FromArgb(229, 83, 75);
                var install = new Button { Text = "Install", Location = new Point(300, 198), Size = new Size(76, 28), FlatStyle = FlatStyle.System };
                var cancel = new Button { Text = "Cancel", Location = new Point(384, 198), Size = new Size(76, 28), FlatStyle = FlatStyle.System, DialogResult = DialogResult.Cancel };
                install.Click += (s, e) =>
                {
                    var folder = _path.Text.Trim().Trim('"');
                    if (folder.Length == 0 || !Path.IsPathRooted(folder)) { _error.Text = "Please give a full folder path, like C:\\Games\\BotScape."; return; }
                    // Always Bot Scape's own folder: a chosen folder that already has other things in it gets a BotScape
                    // folder inside (never the files loose in Documents or Program Files).
                    if (!string.Equals(Path.GetFileName(folder.TrimEnd('\\')), "BotScape", StringComparison.OrdinalIgnoreCase) &&
                        Directory.Exists(folder) && Directory.EnumerateFileSystemEntries(folder).Any())
                        folder = Path.Combine(folder, "BotScape");
                    var problem = Install(folder) ?? (_moveFrom != null ? MoveFrom(_moveFrom, folder) : null);
                    if (problem != null) { _error.Text = problem; return; }
                    var exe = Path.Combine(folder, "BotScape.exe");
                    if (_desktop.Checked) MakeShortcut(Environment.GetFolderPath(Environment.SpecialFolder.DesktopDirectory), exe);
                    if (_startMenu.Checked) MakeShortcut(Environment.GetFolderPath(Environment.SpecialFolder.Programs), exe);
                    Folder = folder;
                    DialogResult = DialogResult.OK;
                    Close();
                };
                AcceptButton = install;
                CancelButton = cancel;
                Controls.AddRange(new Control[] { logo, title, info, _path, browse, _desktop, _startMenu, _error, install, cancel });
            }
        }
    }
}
