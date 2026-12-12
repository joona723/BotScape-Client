using System;
using System.Diagnostics;
using System.IO;
using System.Linq;
using System.Management;
using System.Threading;

namespace BotScape
{
    /// <summary>
    /// BotScape.exe --hub-window ROOT: gives the hub's Edge window the BotScape Hub icon and taskbar identity, as
    /// launcher/hub-window.ps1 does, without PowerShell compiling HubWindow.cs first (user-reported 2026-12-12: the
    /// taskbar showed Edge on the sign-in screen; the script took seconds to start and the first screen stayed Edge's).
    /// It looks every 250 ms at first, so the window is ours about as soon as it opens.
    /// </summary>
    internal static class HubWindowWatch
    {
        internal static void Run(string root)
        {
            var profile = "--user-data-dir=" + Path.Combine(root, ".launcher-window");
            var icon = Path.Combine(root, "assets", "brand", "hub.ico");
            var exe = Path.Combine(root, "BotScape.exe");
            int browserId = 0;
            for (int attempt = 0; attempt < 80 && browserId == 0; attempt++)
            {
                browserId = FindBrowser(profile);
                if (browserId == 0) Thread.Sleep(250);
            }
            if (browserId == 0) return;
            var started = Stopwatch.StartNew();
            while (Alive(browserId))
            {
                try { HubWindow.ApplyToProcess(browserId, icon, exe); } catch (Exception ex) { Debug.WriteLine(ex); }
                Thread.Sleep(started.Elapsed.TotalSeconds < 30 ? 250 : 2000);
            }
        }

        /// <summary>The hub's own Edge (its profile folder, the main process: no --type=), not another Edge.</summary>
        private static int FindBrowser(string profile)
        {
            try
            {
                using (var search = new ManagementObjectSearcher("SELECT ProcessId, CommandLine FROM Win32_Process WHERE Name='msedge.exe'"))
                    foreach (ManagementObject p in search.Get())
                    {
                        var line = p["CommandLine"] as string;
                        if (line == null || line.Contains("--type=")) continue;
                        if (line.Contains("\"" + profile + "\"") || line.Split(' ').Contains(profile)) return Convert.ToInt32(p["ProcessId"]);
                    }
            }
            catch (Exception ex) { Debug.WriteLine(ex); }
            return 0;
        }

        private static bool Alive(int id)
        {
            try { return !Process.GetProcessById(id).HasExited; } catch { return false; }
        }
    }
}
