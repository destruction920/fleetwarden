// FleetWarden - Windows service wrapper (FleetWardenService.exe).
//
// Runs the portal (runtime\python.exe -m fleetwarden) as a Windows service:
//   - settings come from service.conf next to this file (KEY=VALUE lines, passed to the portal as environment variables:
//     FLEETWARDEN_HOME, FLEETWARDEN_HOST, FLEETWARDEN_PORT, FLEETWARDEN_SECURE_COOKIES ...)
//   - the portal and anything it starts run inside a Windows job object, so stopping the service (or this wrapper
//     dying) always ends all of them
//   - if the portal exits on its own it is started again, waiting longer after each quick failure (2 s up to 60 s)
//   - what the portal prints goes to <FLEETWARDEN_HOME>\runtime\service.log (kept below 10 MB, one old copy)
//
// FleetWardenService.exe /console   runs the same thing in a console window (for testing; Enter stops it).
//
// Built by build_windows.py with the C# compiler that ships with Windows (.NET Framework 4.x); C# 5 syntax only.
using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.IO;
using System.Runtime.InteropServices;
using System.ServiceProcess;
using System.Text;
using System.Threading;

public class PortalService : ServiceBase
{
    public const string Name = "FleetWarden";
    readonly object logLock = new object();
    string baseDir;
    string logPath;
    Process child;
    IntPtr job = IntPtr.Zero;
    Thread watcher;
    volatile bool stopping;

    public PortalService()
    {
        ServiceName = Name;
        CanStop = true;
        CanShutdown = true;
        AutoLog = true;
    }

    public static void Main(string[] args)
    {
        if (args.Length > 0 && args[0].Equals("/console", StringComparison.OrdinalIgnoreCase))
        {
            PortalService s = new PortalService();
            s.Begin();
            Console.WriteLine("FleetWarden is running (log: " + s.logPath + "). Press Enter to stop.");
            Console.ReadLine();
            s.End();
            return;
        }
        ServiceBase.Run(new PortalService());
    }

    protected override void OnStart(string[] args) { Begin(); }
    protected override void OnStop() { End(); }
    protected override void OnShutdown() { End(); }

    void Begin()
    {
        baseDir = AppDomain.CurrentDomain.BaseDirectory;
        Dictionary<string, string> conf = ReadConf();
        string home;
        if (!conf.TryGetValue("FLEETWARDEN_HOME", out home) || home.Length == 0) home = Path.Combine(baseDir, "data");
        string runtimeDir = Path.Combine(home, "runtime");
        Directory.CreateDirectory(runtimeDir);
        logPath = Path.Combine(runtimeDir, "service.log");
        job = MakeJob();
        stopping = false;
        watcher = new Thread(Loop);
        watcher.IsBackground = true;
        watcher.Start();
    }

    void End()
    {
        stopping = true;
        Log("Stopping the portal.");
        try
        {
            if (job != IntPtr.Zero) TerminateJobObject(job, 0);
            else if (child != null && !child.HasExited) child.Kill();
        }
        catch (Exception e) { Log("Stop: " + e.Message); }
        if (watcher != null) watcher.Join(15000);
        if (job != IntPtr.Zero) { CloseHandle(job); job = IntPtr.Zero; }
        Log("Stopped.");
    }

    Dictionary<string, string> ReadConf()
    {
        Dictionary<string, string> conf = new Dictionary<string, string>(StringComparer.OrdinalIgnoreCase);
        string path = Path.Combine(baseDir, "service.conf");
        if (!File.Exists(path)) return conf;
        foreach (string raw in File.ReadAllLines(path))
        {
            string line = raw.Trim();
            if (line.Length == 0 || line.StartsWith("#") || line.StartsWith(";")) continue;
            int eq = line.IndexOf('=');
            if (eq <= 0) continue;
            conf[line.Substring(0, eq).Trim()] = line.Substring(eq + 1).Trim();
        }
        return conf;
    }

    void Loop()
    {
        int quickFailures = 0;
        while (!stopping)
        {
            DateTime started = DateTime.UtcNow;
            try
            {
                StartChild();
                child.WaitForExit();
                if (stopping) break;
                Log("The portal stopped by itself (exit code " + child.ExitCode + ").");
            }
            catch (Exception e)
            {
                if (stopping) break;
                Log("The portal could not be started: " + e.Message);
            }
            quickFailures = (DateTime.UtcNow - started).TotalSeconds < 60 ? quickFailures + 1 : 0;
            int wait = Math.Min(60, 2 << Math.Min(quickFailures, 5));
            Log("Starting it again in " + wait + " seconds.");
            for (int i = 0; i < wait * 10 && !stopping; i++) Thread.Sleep(100);
        }
    }

    void StartChild()
    {
        Dictionary<string, string> conf = ReadConf();
        ProcessStartInfo psi = new ProcessStartInfo();
        psi.FileName = Path.Combine(baseDir, "runtime", "python.exe");
        psi.Arguments = "-m fleetwarden";
        psi.WorkingDirectory = baseDir;
        psi.UseShellExecute = false;
        psi.CreateNoWindow = true;
        psi.RedirectStandardInput = true;     // its own (closed) input: never the wrapper's, where a pending read would block Python's start
        psi.RedirectStandardOutput = true;
        psi.RedirectStandardError = true;
        psi.StandardOutputEncoding = Encoding.UTF8;
        psi.StandardErrorEncoding = Encoding.UTF8;
        // a clean environment for the bundled Python: nothing from a Python installed on this machine
        foreach (string k in new string[] { "PYTHONHOME", "PYTHONPATH", "PYTHONSTARTUP", "PYTHONUSERBASE" }) psi.EnvironmentVariables.Remove(k);
        psi.EnvironmentVariables["PYTHONNOUSERSITE"] = "1";
        psi.EnvironmentVariables["PYTHONUNBUFFERED"] = "1";
        psi.EnvironmentVariables["PYTHONIOENCODING"] = "utf-8";
        psi.EnvironmentVariables["FLEETWARDEN_SERVICE"] = "1";
        foreach (KeyValuePair<string, string> kv in conf) psi.EnvironmentVariables[kv.Key] = kv.Value;

        Log("Starting the portal: " + psi.FileName + " " + psi.Arguments);
        child = new Process();
        child.StartInfo = psi;
        child.OutputDataReceived += delegate(object s, DataReceivedEventArgs e) { if (e.Data != null) Log(e.Data, false); };
        child.ErrorDataReceived += delegate(object s, DataReceivedEventArgs e) { if (e.Data != null) Log(e.Data, false); };
        child.Start();
        child.StandardInput.Close();
        if (job != IntPtr.Zero && !AssignProcessToJobObject(job, child.Handle)) Log("Could not add the portal to the job object.");
        child.BeginOutputReadLine();
        child.BeginErrorReadLine();
    }

    void Log(string text) { Log(text, true); }

    void Log(string text, bool stamp)
    {
        lock (logLock)
        {
            try
            {
                if (logPath == null) return;
                FileInfo fi = new FileInfo(logPath);
                if (fi.Exists && fi.Length > 10L * 1024 * 1024)
                {
                    string old = logPath + ".1";
                    if (File.Exists(old)) File.Delete(old);
                    File.Move(logPath, old);
                }
                string line = stamp ? DateTime.Now.ToString("yyyy-MM-dd HH:mm:ss") + " [service] " + text : text;
                File.AppendAllText(logPath, line + Environment.NewLine, Encoding.UTF8);
            }
            catch { /* logging must never stop the service */ }
        }
    }

    // ---- job object: every process the portal starts ends with it ----
    [StructLayout(LayoutKind.Sequential)]
    struct JOBOBJECT_BASIC_LIMIT_INFORMATION
    {
        public long PerProcessUserTimeLimit; public long PerJobUserTimeLimit; public uint LimitFlags;
        public UIntPtr MinimumWorkingSetSize; public UIntPtr MaximumWorkingSetSize; public uint ActiveProcessLimit;
        public UIntPtr Affinity; public uint PriorityClass; public uint SchedulingClass;
    }
    [StructLayout(LayoutKind.Sequential)]
    struct IO_COUNTERS { public ulong a, b, c, d, e, f; }
    [StructLayout(LayoutKind.Sequential)]
    struct JOBOBJECT_EXTENDED_LIMIT_INFORMATION
    {
        public JOBOBJECT_BASIC_LIMIT_INFORMATION BasicLimitInformation; public IO_COUNTERS IoInfo;
        public UIntPtr ProcessMemoryLimit; public UIntPtr JobMemoryLimit; public UIntPtr PeakProcessMemoryUsed; public UIntPtr PeakJobMemoryUsed;
    }
    [DllImport("kernel32.dll", CharSet = CharSet.Unicode)] static extern IntPtr CreateJobObject(IntPtr attrs, string name);
    [DllImport("kernel32.dll")] static extern bool SetInformationJobObject(IntPtr job, int infoClass, IntPtr info, uint length);
    [DllImport("kernel32.dll")] static extern bool AssignProcessToJobObject(IntPtr job, IntPtr process);
    [DllImport("kernel32.dll")] static extern bool TerminateJobObject(IntPtr job, uint exitCode);
    [DllImport("kernel32.dll")] static extern bool CloseHandle(IntPtr handle);

    static IntPtr MakeJob()
    {
        IntPtr h = CreateJobObject(IntPtr.Zero, null);
        if (h == IntPtr.Zero) return h;
        JOBOBJECT_EXTENDED_LIMIT_INFORMATION info = new JOBOBJECT_EXTENDED_LIMIT_INFORMATION();
        info.BasicLimitInformation.LimitFlags = 0x2000;   // JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        int size = Marshal.SizeOf(typeof(JOBOBJECT_EXTENDED_LIMIT_INFORMATION));
        IntPtr p = Marshal.AllocHGlobal(size);
        try
        {
            Marshal.StructureToPtr(info, p, false);
            SetInformationJobObject(h, 9, p, (uint)size);   // JobObjectExtendedLimitInformation
        }
        finally { Marshal.FreeHGlobal(p); }
        return h;
    }
}
