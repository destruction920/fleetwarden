// FleetWarden - Windows installer and uninstaller (one program: setup.exe; a copy is kept as uninstall.exe).
//
// Install (needs administrator rights; Windows asks):
//   - program files to  C:\Program Files\FleetWarden  (the bundled Python runtime, the portal, the service wrapper)
//   - data to           C:\ProgramData\FleetWarden    (accounts, servers, saved passwords, history; only
//                                                           SYSTEM and Administrators may open it)
//   - a Windows service named "FleetWarden" that starts with Windows and restarts after a failure
//   - a Start menu entry that opens the portal, an entry in Settings > Apps (Uninstall), optionally a firewall rule
// Running it again on a machine that has the portal updates it in place and keeps the data and settings.
//
// Uninstall (Settings > Apps, Start menu right-click > Uninstall, or uninstall.exe): stops and removes the service,
// the program files, the Start menu entry, the firewall rule and the Apps entry. The data is kept unless asked.
//
// Silent use (for software deployment tools; exit code 0 = done):
//   setup.exe /S [/DIR=path] [/DATA=path] [/PORT=8080] [/NETWORK]
//   uninstall.exe /S [/PURGE]          /PURGE also deletes the data
//
// C# 5 only: compiled by build_windows.py with the compiler that ships with Windows.
using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.Drawing;
using System.IO;
using System.IO.Compression;
using System.Net;
using System.Net.Sockets;
using System.Reflection;
using System.ServiceProcess;
using System.Text;
using System.Threading;
using System.Windows.Forms;
using Microsoft.Win32;

static class Product
{
    public const string Name = "FleetWarden";
    public const string Service = "FleetWarden";
    public const string Key = @"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall\FleetWarden";
    public const string Firewall = "FleetWarden";
    public static string Version { get { return BuildInfo.Version; } }
    public static string StartMenuLink { get { return Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.CommonPrograms), Name + ".lnk"); } }
}

class Options
{
    public string Dir = Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.ProgramFiles), Product.Name);
    public string Data = Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.CommonApplicationData), Product.Name);
    public int Port = 8080;
    public bool Network;
    public bool Upgrade;
    public string OldVersion = "";
    public bool Silent;
    public bool Purge;

    public string Host { get { return Network ? "0.0.0.0" : "127.0.0.1"; } }
    public string LocalUrl { get { return "http://localhost:" + Port + "/"; } }

    // what an earlier install recorded in its Apps entry
    public static Options Installed()
    {
        using (RegistryKey k = RegistryKey.OpenBaseKey(RegistryHive.LocalMachine, RegistryView.Registry64).OpenSubKey(Product.Key))
        {
            if (k == null) return null;
            Options o = new Options();
            o.Upgrade = true;
            o.Dir = (string)k.GetValue("InstallLocation", o.Dir);
            o.Data = (string)k.GetValue("DataFolder", o.Data);
            o.OldVersion = (string)k.GetValue("DisplayVersion", "");
            int port;
            if (int.TryParse(Convert.ToString(k.GetValue("Port", "8080")), out port)) o.Port = port;
            o.Network = Convert.ToString(k.GetValue("Host", "127.0.0.1")) != "127.0.0.1";
            return o;
        }
    }
}

static class Setup
{
    static string logFile = Path.Combine(Path.GetTempPath(), "fleetwarden-setup.log");

    [STAThread]
    static int Main(string[] args)
    {
        Dictionary<string, string> a = ParseArgs(args);
        string exeName = Path.GetFileName(Application.ExecutablePath).ToLowerInvariant();
        bool uninstall = a.ContainsKey("UNINSTALL") || exeName.StartsWith("uninstall");
        try { File.WriteAllText(logFile, ""); } catch { }

        if (a.ContainsKey("STAGE")) return Stage(a["STAGE"], a);          // testing: unpack and configure only, no service/registry
        if (a.ContainsKey("SHOTS")) { Wizard.Shots(a["SHOTS"]); return 0; } // testing: draw each page to a PNG

        if (!uninstall && !Environment.Is64BitOperatingSystem)
        {
            const string need = "FleetWarden needs 64-bit Windows 10 or 11, or Windows Server 2016 or newer.";
            if (a.ContainsKey("S")) Console.Error.WriteLine(need); else MessageBox.Show(need, Product.Name);
            return 1;
        }
        if (uninstall)
        {
            Options o = Options.Installed() ?? new Options();
            o.Silent = a.ContainsKey("S");
            o.Purge = a.ContainsKey("PURGE");
            if (o.Silent) return Engine.Uninstall(o, null) ? 0 : 1;
            Application.EnableVisualStyles();
            Application.Run(new Wizard(o, true));
            return 0;
        }

        Options opts = Options.Installed() ?? new Options();
        if (!opts.Upgrade)
        {
            if (a.ContainsKey("DIR")) opts.Dir = a["DIR"];
            if (a.ContainsKey("DATA")) opts.Data = a["DATA"];
            if (a.ContainsKey("NETWORK")) opts.Network = true;
            int port;
            if (a.ContainsKey("PORT") && int.TryParse(a["PORT"], out port)) opts.Port = port;
            else opts.Port = Engine.FreePort(opts.Port);
        }
        opts.Silent = a.ContainsKey("S");
        if (opts.Silent) return Engine.Install(opts, null) ? 0 : 1;
        Application.EnableVisualStyles();
        Application.Run(new Wizard(opts, false));
        return 0;
    }

    static Dictionary<string, string> ParseArgs(string[] args)
    {
        Dictionary<string, string> d = new Dictionary<string, string>(StringComparer.OrdinalIgnoreCase);
        foreach (string arg in args)
        {
            string s = arg.TrimStart('/', '-');
            int eq = s.IndexOf('=');
            if (eq > 0) d[s.Substring(0, eq)] = s.Substring(eq + 1).Trim('"');
            else d[s] = "";
        }
        return d;
    }

    static int Stage(string dir, Dictionary<string, string> a)
    {
        Options o = new Options();
        o.Dir = dir;
        o.Data = a.ContainsKey("DATA") ? a["DATA"] : Path.Combine(dir, "data");
        int port;
        if (a.ContainsKey("PORT") && int.TryParse(a["PORT"], out port)) o.Port = port;
        Engine.Unpack(o, null);
        Engine.WriteConfig(o, true);
        Directory.CreateDirectory(o.Data);
        Console.WriteLine("Staged in " + dir);
        return 0;
    }

    public static void Log(string text)
    {
        try { File.AppendAllText(logFile, DateTime.Now.ToString("HH:mm:ss ") + text + Environment.NewLine); } catch { }
    }
    public static string LogFile { get { return logFile; } }
}

// ------------------------------------------------------------------------------------------------ the work itself
static class Engine
{
    public delegate void Progress(int percent, string text);

    static void Say(Progress p, int percent, string text)
    {
        Setup.Log(text);
        if (p != null) p(percent, text);
    }

    public static int FreePort(int wanted)
    {
        for (int port = wanted; port < wanted + 20; port++) if (PortFree(port)) return port;
        return wanted;
    }

    public static bool PortFree(int port)
    {
        foreach (IPAddress addr in new IPAddress[] { IPAddress.Loopback, IPAddress.Any })
        {
            TcpListener l = new TcpListener(addr, port);
            l.ExclusiveAddressUse = true;
            try { l.Start(); l.Stop(); }
            catch (SocketException) { return false; }
        }
        return true;
    }

    public static bool Install(Options o, Progress p)
    {
        try
        {
            Say(p, 2, o.Upgrade ? "Updating " + Product.Name + " " + o.OldVersion + " to " + Product.Version : "Installing " + Product.Name + " " + Product.Version);
            if (!o.Upgrade && !PortFree(o.Port)) throw new Exception("Port " + o.Port + " is used by another program. Choose another port.");
            if (ServiceExists())
            {
                Say(p, 5, "Stopping the service");
                StopService();
            }
            Unpack(o, p);
            Say(p, 82, "Writing the settings");
            WriteConfig(o, !o.Upgrade || !File.Exists(Path.Combine(o.Dir, "service.conf")));
            PrepareData(o);
            File.Copy(Application.ExecutablePath, Path.Combine(o.Dir, "uninstall.exe"), true);
            Register(o);   // the Apps entry first: whatever happens next, Settings > Apps can remove it

            Say(p, 86, "Registering the Windows service");
            string bin = "\"" + Path.Combine(o.Dir, "FleetWardenService.exe") + "\"";
            if (ServiceExists()) Sc("config " + Product.Service + " binPath= \"" + bin.Replace("\"", "\\\"") + "\" start= delayed-auto");
            else Sc("create " + Product.Service + " binPath= \"" + bin.Replace("\"", "\\\"") + "\" start= delayed-auto DisplayName= \"" + Product.Name + "\"", true);
            Sc("description " + Product.Service + " \"Web portal for PostgreSQL, MySQL and MariaDB servers. Open " + o.LocalUrl + "\"");
            Sc("failure " + Product.Service + " reset= 86400 actions= restart/5000/restart/15000/restart/60000");

            Say(p, 89, "Firewall");
            Run("netsh.exe", "advfirewall firewall delete rule name=\"" + Product.Firewall + "\"");
            if (o.Network)
                Run("netsh.exe", "advfirewall firewall add rule name=\"" + Product.Firewall + "\" dir=in action=allow protocol=TCP localport=" + o.Port + " profile=domain,private", true);

            Say(p, 91, "Start menu and Apps entry");
            MakeShortcut(Product.StartMenuLink, o);
            Register(o);   // again, now with the final size

            Say(p, 93, "Starting the service");
            Sc("start " + Product.Service, true);
            Say(p, 95, "Waiting for the portal to answer");
            if (!WaitHealthy(o.Port, 90)) throw new Exception("The service started but the portal does not answer on port " + o.Port + ". See " + Path.Combine(o.Data, "runtime", "service.log"));
            Say(p, 100, "Done");
            try { File.Copy(Setup.LogFile, Path.Combine(o.Data, "runtime", "install.log"), true); } catch { }
            return true;
        }
        catch (Exception e)
        {
            Say(p, -1, "Failed: " + e.Message);
            return false;
        }
    }

    public static void Unpack(Options o, Progress p)
    {
        Directory.CreateDirectory(o.Dir);
        string runtime = Path.Combine(o.Dir, "runtime");
        if (Directory.Exists(runtime))
        {
            Say(p, 8, "Removing the previous program files");
            DeleteDir(runtime);
        }
        using (Stream s = Assembly.GetExecutingAssembly().GetManifestResourceStream("payload.zip"))
        using (ZipArchive zip = new ZipArchive(s, ZipArchiveMode.Read))
        {
            int total = zip.Entries.Count, done = 0;
            string root = Path.GetFullPath(o.Dir) + Path.DirectorySeparatorChar;
            foreach (ZipArchiveEntry e in zip.Entries)
            {
                string target = Path.GetFullPath(Path.Combine(o.Dir, e.FullName));
                if (!target.StartsWith(root, StringComparison.OrdinalIgnoreCase)) throw new Exception("Bad file in the package: " + e.FullName);
                if (e.FullName.EndsWith("/")) { Directory.CreateDirectory(target); }
                else
                {
                    Directory.CreateDirectory(Path.GetDirectoryName(target));
                    using (Stream from = e.Open())
                    using (FileStream to = File.Create(target)) from.CopyTo(to);
                }
                done++;
                if (p != null && done % 200 == 0) p(10 + done * 70 / total, "Copying files (" + done + " of " + total + ")");
            }
            Say(p, 80, "Copied " + total + " files");
        }
    }

    public static void WriteConfig(Options o, bool fresh)
    {
        string conf = Path.Combine(o.Dir, "service.conf");
        if (fresh)
            File.WriteAllText(conf,
                "# FleetWarden settings. Restart the \"" + Product.Name + "\" service after a change.\r\n" +
                "# All settings: Help > Configuration in the portal.\r\n" +
                "\r\n" +
                "FLEETWARDEN_HOME=" + o.Data + "\r\nFLEETWARDEN_HOST=" + o.Host + "\r\nFLEETWARDEN_PORT=" + o.Port + "\r\n" +
                "# FLEETWARDEN_SECURE_COOKIES=1\r\n" +
                "\r\n" +
                "# FLEETWARDEN_SMTP_HOST=\r\n" +
                "# FLEETWARDEN_SMTP_PORT=587\r\n" +
                "# FLEETWARDEN_SMTP_SECURITY=starttls\r\n" +
                "# FLEETWARDEN_SMTP_USER=\r\n" +
                "# FLEETWARDEN_SMTP_PASSWORD=\r\n" +
                "# FLEETWARDEN_SMTP_FROM=\r\n");
        // it may hold the email password: administrators and the service only (also on updates)
        Run("icacls.exe", "\"" + conf + "\" /inheritance:r /grant:r *S-1-5-18:F *S-1-5-32-544:F", true);
        File.WriteAllText(Path.Combine(o.Dir, "fleetwarden.cmd"),
            "@echo off\r\n" +
            "rem FleetWarden command line (fleetwarden --help). Run as administrator.\r\n" +
            "setlocal\r\n" +
            "for /f \"usebackq eol=# tokens=1* delims==\" %%a in (\"%~dp0service.conf\") do set \"%%a=%%b\"\r\n" +
            "set PYTHONNOUSERSITE=1\r\n" +
            "\"%~dp0runtime\\python.exe\" -m fleetwarden %*\r\n");
    }

    static void PrepareData(Options o)
    {
        bool fresh = !Directory.Exists(o.Data) || Directory.GetFileSystemEntries(o.Data).Length == 0;
        Directory.CreateDirectory(o.Data);
        Directory.CreateDirectory(Path.Combine(o.Data, "runtime"));
        if (fresh)   // saved server passwords live here: only SYSTEM (the service) and Administrators may open it
            Run("icacls.exe", "\"" + o.Data + "\" /inheritance:r /grant:r *S-1-5-18:(OI)(CI)F *S-1-5-32-544:(OI)(CI)F", true);
    }

    static void Register(Options o)
    {
        using (RegistryKey k = RegistryKey.OpenBaseKey(RegistryHive.LocalMachine, RegistryView.Registry64).CreateSubKey(Product.Key))
        {
            string un = "\"" + Path.Combine(o.Dir, "uninstall.exe") + "\"";
            k.SetValue("DisplayName", Product.Name);
            k.SetValue("DisplayVersion", Product.Version);
            k.SetValue("Publisher", Product.Name);
            k.SetValue("DisplayIcon", Path.Combine(o.Dir, "uninstall.exe") + ",0");
            k.SetValue("InstallLocation", o.Dir);
            k.SetValue("InstallDate", DateTime.Now.ToString("yyyyMMdd"));
            k.SetValue("UninstallString", un);
            k.SetValue("QuietUninstallString", un + " /S");
            k.SetValue("URLInfoAbout", o.LocalUrl);
            k.SetValue("NoModify", 1, RegistryValueKind.DWord);
            k.SetValue("NoRepair", 1, RegistryValueKind.DWord);
            k.SetValue("EstimatedSize", (int)(DirSize(o.Dir) / 1024), RegistryValueKind.DWord);
            k.SetValue("DataFolder", o.Data);
            k.SetValue("Port", o.Port.ToString());
            k.SetValue("Host", o.Host);
        }
    }

    static void MakeShortcut(string path, Options o)
    {
        // a normal .lnk (so Start shows it with Uninstall in its menu) that opens the portal in the default browser
        Type t = Type.GetTypeFromProgID("WScript.Shell");
        object shell = Activator.CreateInstance(t);
        object lnk = t.InvokeMember("CreateShortcut", BindingFlags.InvokeMethod, null, shell, new object[] { path });
        Type lt = lnk.GetType();
        lt.InvokeMember("TargetPath", BindingFlags.SetProperty, null, lnk, new object[] { Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.Windows), "explorer.exe") });
        lt.InvokeMember("Arguments", BindingFlags.SetProperty, null, lnk, new object[] { o.LocalUrl });
        lt.InvokeMember("Description", BindingFlags.SetProperty, null, lnk, new object[] { "Open " + Product.Name + " in the browser" });
        lt.InvokeMember("IconLocation", BindingFlags.SetProperty, null, lnk, new object[] { Path.Combine(o.Dir, "fleetwarden.ico") + ",0" });
        lt.InvokeMember("Save", BindingFlags.InvokeMethod, null, lnk, null);
    }

    public static bool Uninstall(Options o, Progress p)
    {
        try
        {
            Say(p, 5, "Stopping the service");
            if (ServiceExists())
            {
                StopService();
                Sc("delete " + Product.Service);
            }
            Say(p, 30, "Removing the firewall rule and the Start menu entry");
            Run("netsh.exe", "advfirewall firewall delete rule name=\"" + Product.Firewall + "\"");
            if (File.Exists(Product.StartMenuLink)) File.Delete(Product.StartMenuLink);
            using (RegistryKey k = RegistryKey.OpenBaseKey(RegistryHive.LocalMachine, RegistryView.Registry64))
                k.DeleteSubKeyTree(Product.Key, false);

            Say(p, 45, "Removing the program files");
            string me = Path.GetFullPath(Application.ExecutablePath);
            bool insideDir = me.StartsWith(Path.GetFullPath(o.Dir) + Path.DirectorySeparatorChar, StringComparison.OrdinalIgnoreCase);
            if (Directory.Exists(o.Dir))
            {
                foreach (string d in Directory.GetDirectories(o.Dir)) DeleteDir(d);
                foreach (string f in Directory.GetFiles(o.Dir)) if (!string.Equals(Path.GetFullPath(f), me, StringComparison.OrdinalIgnoreCase)) TryDelete(f);
            }
            if (o.Purge && Directory.Exists(o.Data))
            {
                Say(p, 75, "Deleting the data");
                DeleteDir(o.Data);
            }
            if (insideDir)   // this program is still running from the folder: remove it and the folder once it has exited
                Process.Start(new ProcessStartInfo(Path.Combine(Environment.SystemDirectory, "cmd.exe"),
                    "/c ping 127.0.0.1 -n 4 > nul & rd /s /q \"" + o.Dir + "\"") { WindowStyle = ProcessWindowStyle.Hidden, CreateNoWindow = true, UseShellExecute = false });
            else if (Directory.Exists(o.Dir)) DeleteDir(o.Dir);
            Say(p, 100, "Done");
            return true;
        }
        catch (Exception e)
        {
            Say(p, -1, "Failed: " + e.Message);
            return false;
        }
    }

    // ---- helpers
    public static bool ServiceExists()
    {
        foreach (ServiceController s in ServiceController.GetServices()) if (s.ServiceName.Equals(Product.Service, StringComparison.OrdinalIgnoreCase)) return true;
        return false;
    }

    static void StopService()
    {
        using (ServiceController s = new ServiceController(Product.Service))
        {
            if (s.Status != ServiceControllerStatus.Stopped && s.Status != ServiceControllerStatus.StopPending) s.Stop();
            s.WaitForStatus(ServiceControllerStatus.Stopped, TimeSpan.FromSeconds(60));
        }
        Thread.Sleep(1000);   // the job object has ended the portal; give Windows a moment to release its files
    }

    static bool WaitHealthy(int port, int seconds)
    {
        DateTime until = DateTime.UtcNow.AddSeconds(seconds);
        while (DateTime.UtcNow < until)
        {
            try
            {
                HttpWebRequest r = (HttpWebRequest)WebRequest.Create("http://127.0.0.1:" + port + "/healthz");
                r.Timeout = 3000;
                r.Proxy = null;
                using (HttpWebResponse resp = (HttpWebResponse)r.GetResponse()) if ((int)resp.StatusCode == 200) return true;
            }
            catch { }
            Thread.Sleep(1000);
        }
        return false;
    }

    static void Sc(string args) { Sc(args, false); }
    static void Sc(string args, bool mustWork) { Run("sc.exe", args, mustWork); }
    static int Run(string exe, string args) { return Run(exe, args, false); }

    static int Run(string exe, string args, bool mustWork)
    {
        ProcessStartInfo psi = new ProcessStartInfo(Path.Combine(Environment.SystemDirectory, exe), args);
        psi.UseShellExecute = false;
        psi.CreateNoWindow = true;
        psi.RedirectStandardOutput = true;
        psi.RedirectStandardError = true;
        using (Process proc = Process.Start(psi))
        {
            string output = proc.StandardOutput.ReadToEnd() + proc.StandardError.ReadToEnd();
            proc.WaitForExit();
            Setup.Log("  " + exe + " " + args + " -> " + proc.ExitCode + (output.Trim().Length > 0 ? ": " + output.Trim().Replace("\r\n", " ") : ""));
            if (mustWork && proc.ExitCode != 0) throw new Exception(exe + " failed (" + proc.ExitCode + "): " + output.Trim());
            return proc.ExitCode;
        }
    }

    static void DeleteDir(string dir)
    {
        for (int i = 0; i < 10; i++)
        {
            try { if (Directory.Exists(dir)) Directory.Delete(dir, true); return; }
            catch (IOException) { Thread.Sleep(1000); }
            catch (UnauthorizedAccessException)
            {
                foreach (string f in Directory.GetFiles(dir, "*", SearchOption.AllDirectories)) File.SetAttributes(f, FileAttributes.Normal);
                Thread.Sleep(500);
            }
        }
        Directory.Delete(dir, true);
    }

    static void TryDelete(string f) { try { File.Delete(f); } catch (Exception e) { Setup.Log("  could not delete " + f + ": " + e.Message); } }

    static long DirSize(string dir)
    {
        long n = 0;
        try { foreach (string f in Directory.GetFiles(dir, "*", SearchOption.AllDirectories)) n += new FileInfo(f).Length; } catch { }
        return n;
    }
}

// ------------------------------------------------------------------------------------------------ the windows
class Wizard : Form
{
    readonly Options o;
    readonly bool uninstall;
    readonly float k;                       // screen scale: 1.0 at 96 dpi (100 %), 1.5 at 144 dpi (150 %)
    readonly Label title = new Label(), subtitle = new Label();
    readonly FlowLayoutPanel body = new FlowLayoutPanel();
    readonly Button back = new Button(), next = new Button(), cancel = new Button();
    readonly TextBox dirBox = new TextBox(), dataBox = new TextBox();
    readonly NumericUpDown portBox = new NumericUpDown();
    readonly RadioButton onlyHere = new RadioButton(), network = new RadioButton();
    readonly CheckBox openNow = new CheckBox(), purge = new CheckBox();
    readonly ProgressBar bar = new ProgressBar();
    readonly Label status = new Label();
    string page;
    bool ok;

    static readonly Color Muted = Color.FromArgb(90, 98, 112);
    static readonly Color Soft = Color.FromArgb(244, 247, 251);

    int S(int v) { return (int)Math.Round(v * k); }
    int Inner { get { return ClientSize.Width - body.Padding.Horizontal - 2; } }

    public Wizard(Options options, bool uninstallMode)
    {
        o = options;
        uninstall = uninstallMode;
        AutoScaleMode = AutoScaleMode.None;
        using (Graphics g = CreateGraphics()) k = g.DpiX / 96f;
        Text = (uninstall ? "Uninstall " : "Install ") + Product.Name;
        Font = new Font("Segoe UI", 9F);
        FormBorderStyle = FormBorderStyle.FixedDialog;
        MaximizeBox = false;
        MinimizeBox = false;
        StartPosition = FormStartPosition.CenterScreen;
        ClientSize = new Size(S(620), S(480));
        BackColor = Color.White;
        try { Icon = Icon.ExtractAssociatedIcon(Application.ExecutablePath); } catch { }

        Panel head = new Panel { Dock = DockStyle.Top, Height = S(74), BackColor = Soft };
        title.AutoSize = true; title.Font = new Font("Segoe UI Semibold", 13F); title.Location = new Point(S(22), S(12));
        subtitle.AutoSize = true; subtitle.ForeColor = Muted; subtitle.Location = new Point(S(24), S(44));
        head.Controls.Add(title); head.Controls.Add(subtitle);
        Panel line = new Panel { Dock = DockStyle.Top, Height = 1, BackColor = Color.FromArgb(222, 226, 232) };
        Panel line2 = new Panel { Dock = DockStyle.Bottom, Height = 1, BackColor = Color.FromArgb(222, 226, 232) };

        Panel foot = new Panel { Dock = DockStyle.Bottom, Height = S(58), BackColor = Soft };
        Size bs = new Size(S(92), S(30));
        int by = (S(58) - bs.Height) / 2, right = ClientSize.Width - S(20);
        cancel.Size = bs; cancel.Location = new Point(right - bs.Width, by); cancel.Text = "Cancel"; cancel.Click += delegate { Close(); };
        next.Size = bs; next.Location = new Point(cancel.Left - S(8) - bs.Width, by); next.Click += delegate { Next(); };
        back.Size = bs; back.Location = new Point(next.Left - S(8) - bs.Width, by); back.Text = "< Back"; back.Click += delegate { Show("options"); };
        foot.Controls.AddRange(new Control[] { back, next, cancel });

        body.Dock = DockStyle.Fill;
        body.FlowDirection = FlowDirection.TopDown;
        body.WrapContents = false;
        body.AutoScroll = false;
        body.Padding = new Padding(S(24), S(16), S(24), S(8));
        Controls.Add(body); Controls.Add(line); Controls.Add(head); Controls.Add(line2); Controls.Add(foot);
        AcceptButton = next;
        FormClosing += delegate(object s, FormClosingEventArgs e) { if (page == "work") e.Cancel = true; };

        dirBox.Text = o.Dir; dataBox.Text = o.Data;
        portBox.Minimum = 1; portBox.Maximum = 65535; portBox.Value = o.Port;
        onlyHere.Text = "Only this computer"; onlyHere.Checked = !o.Network; onlyHere.AutoSize = true;
        network.Text = "This computer and other computers on the network"; network.Checked = o.Network; network.AutoSize = true;
        openNow.Text = "Open the portal now"; openNow.Checked = true; openNow.AutoSize = true;
        purge.Text = "Also delete the portal's data"; purge.AutoSize = true;

        Show(uninstall ? "confirm" : "welcome");
    }

    // a wrapping line of text, below the previous one
    Label Say(string text, int gap) { return Say(text, gap, Color.Black, null); }
    Label Say(string text, int gap, Color color) { return Say(text, gap, color, null); }
    Label Say(string text, int gap, Color color, Font font)
    {
        Label l = new Label { Text = text, ForeColor = color, AutoSize = true, MaximumSize = new Size(Inner, 0) };
        if (font != null) l.Font = font;
        return (Label)Add(l, gap);
    }

    Control Add(Control c, int gap)
    {
        c.Margin = new Padding(0, S(gap), 0, 0);
        body.Controls.Add(c);
        return c;
    }

    void Show(string name)
    {
        page = name;
        body.SuspendLayout();
        body.Controls.Clear();
        back.Visible = name == "options";
        cancel.Visible = name != "done" && name != "work";
        next.Visible = name != "work";
        next.Left = cancel.Visible ? cancel.Left - S(8) - next.Width : cancel.Left;
        switch (name)
        {
            case "welcome":
                title.Text = o.Upgrade ? "Update " + Product.Name : "Install " + Product.Name;
                subtitle.Text = "Version " + Product.Version;
                if (o.Upgrade)
                {
                    Say(Product.Name + " " + o.OldVersion + " is installed on this computer. This updates it to version " + Product.Version + ".", 0);
                    Say("Your accounts, servers, settings and history are kept. The portal stops for about a minute while it is updated.", 10, Muted);
                    next.Text = "Update";
                }
                else
                {
                    Say("A web portal for PostgreSQL, MySQL and MariaDB servers. It runs as a Windows service and opens in your browser.", 0);
                    Say("Free and open-source software under the Apache License 2.0.", 14, Muted);
                    next.Text = "Next >";
                }
                break;

            case "options":
                title.Text = "Where and how it runs";
                subtitle.Text = "The defaults suit most computers.";
                Folder("Program folder", dirBox, 0);
                Folder("Data folder", dataBox, 10);
                Say("Only administrators of this computer can open it.", 2, Muted);
                Say("Port", 12);
                Panel portRow = new Panel { Size = new Size(Inner, S(28)) };
                portBox.Size = new Size(S(90), S(26)); portBox.Location = new Point(0, 0);
                Label portHint = new Label { Text = "The address becomes http://localhost:<port>", ForeColor = Muted, AutoSize = true, Location = new Point(S(102), S(4)) };
                portRow.Controls.Add(portBox); portRow.Controls.Add(portHint);
                Add(portRow, 2);
                Say("Who can open the portal", 10);
                Add(onlyHere, 2);
                Add(network, 0);
                Say("Opens the port in Windows Firewall. Use HTTPS beyond a trusted network.", 0, Muted).Margin = new Padding(S(18), 0, 0, 0);
                next.Text = "Install";
                break;

            case "confirm":
                title.Text = "Uninstall " + Product.Name;
                subtitle.Text = "Version " + Product.Version;
                Say("The service is stopped and removed, together with the program files, the Start menu entry and the firewall rule.", 0);
                Add(purge, 14);
                Say("Accounts, servers, saved passwords and history. This cannot be undone. Unticked, the data is kept for a later install.", 0, Muted).Margin = new Padding(S(18), 0, 0, 0);
                next.Text = "Uninstall";
                break;

            case "work":
                title.Text = uninstall ? "Uninstalling" : (o.Upgrade ? "Updating" : "Installing");
                subtitle.Text = "This takes a minute.";
                bar.Size = new Size(Inner, S(20)); bar.Value = 0;
                Add(bar, 24);
                status.AutoSize = true; status.MaximumSize = new Size(Inner, 0); status.ForeColor = Muted;
                Add(status, 10);
                break;

            case "done":
                next.Text = "Finish";
                if (!ok)
                {
                    title.Text = "That did not work";
                    subtitle.Text = "Fix the cause and run setup again, or remove it under Settings > Apps.";
                    Say(status.Text, 0, Color.FromArgb(176, 32, 32));
                    Say("Details: " + Setup.LogFile, 12, Muted);
                    next.Text = "Close";
                }
                else if (uninstall)
                {
                    title.Text = Product.Name + " was removed";
                    subtitle.Text = "";
                    Say(o.Purge ? "The program and its data were deleted." : "The program was removed. The data was kept in " + o.Data + ": installing again uses it.", 0);
                }
                else
                {
                    title.Text = Product.Name + " is running";
                    subtitle.Text = "Installed as the Windows service \"" + Product.Name + "\".";
                    LinkLabel link = new LinkLabel { Text = o.LocalUrl, AutoSize = true, Font = new Font("Segoe UI", 11F) };
                    link.LinkClicked += delegate { Open(o.LocalUrl); };
                    Add(link, 0);
                    if (o.Network) Say("Other computers: http://" + Environment.MachineName.ToLowerInvariant() + ":" + o.Port + "/", 6, Muted);
                    if (!o.Upgrade) Say("Open it to create the administrator account.", 12);
                    Add(openNow, 14);
                }
                break;
        }
        body.ResumeLayout();
    }

    void Folder(string label, TextBox box, int gap)
    {
        Say(label, gap);
        Panel row = new Panel { Size = new Size(Inner, S(30)) };
        Button b = new Button { Text = "Browse...", Size = new Size(S(92), S(28)) };
        b.Location = new Point(row.Width - b.Width, 0);
        box.Location = new Point(0, S(2)); box.Width = row.Width - b.Width - S(8);
        b.Click += delegate
        {
            using (FolderBrowserDialog d = new FolderBrowserDialog { SelectedPath = box.Text, ShowNewFolderButton = true })
                if (d.ShowDialog(this) == DialogResult.OK) box.Text = d.SelectedPath;
        };
        row.Controls.Add(box); row.Controls.Add(b);
        Add(row, 2);
    }

    void Next()
    {
        if (page == "welcome") { if (o.Upgrade) Work(); else Show("options"); return; }
        if (page == "options")
        {
            o.Dir = dirBox.Text.Trim(); o.Data = dataBox.Text.Trim(); o.Port = (int)portBox.Value; o.Network = network.Checked;
            if (!Path.IsPathRooted(o.Dir) || !Path.IsPathRooted(o.Data)) { MessageBox.Show(this, "Give full folder paths, for example C:\\Program Files\\" + Product.Name + ".", Text); return; }
            if (!Engine.PortFree(o.Port)) { MessageBox.Show(this, "Port " + o.Port + " is used by another program on this computer. Choose another port, for example " + Engine.FreePort(o.Port + 1) + ".", Text); return; }
            Work();
            return;
        }
        if (page == "confirm") { o.Purge = purge.Checked; Work(); return; }
        if (page == "done")
        {
            if (ok && !uninstall && openNow.Checked) Open(o.LocalUrl);
            Close();
        }
    }

    void Work()
    {
        Show("work");
        Engine.Progress report = delegate(int percent, string text)
        {
            BeginInvoke((MethodInvoker)delegate
            {
                if (percent >= 0) bar.Value = Math.Max(0, Math.Min(100, percent));
                status.Text = text;
            });
        };
        Thread t = new Thread(delegate()
        {
            ok = uninstall ? Engine.Uninstall(o, report) : Engine.Install(o, report);
            BeginInvoke((MethodInvoker)delegate { if (!ok) status.Text = status.Text.Replace("Failed: ", ""); page = "done"; Show("done"); });
        });
        t.IsBackground = true;
        t.Start();
    }

    static void Open(string url) { try { Process.Start(url); } catch { } }

    // testing aid: every page drawn to a PNG (no install happens)
    public static void Shots(string dir)
    {
        Directory.CreateDirectory(dir);
        Options o = new Options();
        string[][] runs = new string[][] { new string[] { "install", "welcome", "options" }, new string[] { "uninstall", "confirm" } };
        foreach (string[] run in runs)
        {
            Wizard w = new Wizard(o, run[0] == "uninstall");
            w.StartPosition = FormStartPosition.Manual;
            w.Location = new Point(-4000, -4000);
            w.Show();
            for (int i = 1; i < run.Length; i++) Snap(w, run[i], Path.Combine(dir, run[0] + "-" + run[i] + ".png"));
            if (run[0] == "install")
            {
                w.page = "work"; w.Show("work"); w.bar.Value = 45; w.status.Text = "Copying files (1200 of 2600)"; Grab(w, Path.Combine(dir, "install-work.png"));
                w.ok = true; w.o.Network = true; Snap(w, "done", Path.Combine(dir, "install-done.png"));
                w.ok = false; w.status.Text = "Port 8080 is used by another program. Choose another port."; Snap(w, "done", Path.Combine(dir, "install-failed.png"));
                w.o.Upgrade = true; w.o.OldVersion = "0.0.9"; Snap(w, "welcome", Path.Combine(dir, "update-welcome.png"));
            }
            else { w.ok = true; Snap(w, "done", Path.Combine(dir, "uninstall-done.png")); }
            w.page = "done";
            w.Close();
        }
    }

    static void Snap(Wizard w, string page, string file) { w.Show(page); Grab(w, file); }
    static void Grab(Wizard w, string file)
    {
        Application.DoEvents();
        using (Bitmap b = new Bitmap(w.Width, w.Height))
        {
            w.DrawToBitmap(b, new Rectangle(0, 0, w.Width, w.Height));
            b.Save(file, System.Drawing.Imaging.ImageFormat.Png);
        }
    }
}
