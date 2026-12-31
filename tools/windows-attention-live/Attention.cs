using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.Drawing;
using System.Globalization;
using System.IO;
using System.IO.Pipes;
using System.Media;
using System.Runtime.InteropServices;
using System.Security.AccessControl;
using System.Security.Cryptography;
using System.Security.Principal;
using System.Text;
using System.Text.RegularExpressions;
using System.Threading;
using System.Threading.Tasks;
using System.Windows.Forms;

internal static class Attention
{
    internal const int LimitSeconds = 55;
    internal const int LiveCycleMs = 2400;
    private const int NoLiveLease = 7;
    private const int StorageFailure = 3, IpcFailure = 4, DesktopFailure = 5, AudioFailure = 6;

    [DllImport("kernel32.dll", CharSet = CharSet.Unicode, SetLastError = true)]
    private static extern Microsoft.Win32.SafeHandles.SafeFileHandle CreateFile(
        string path, uint access, uint share, IntPtr security, uint creation, uint flags, IntPtr template);
    [DllImport("winmm.dll")]
    private static extern uint waveOutGetNumDevs();
    [DllImport("winmm.dll", EntryPoint = "waveOutGetDevCapsW")]
    private static extern uint waveOutGetDevCaps(UIntPtr endpoint, [Out] byte[] caps, uint size);

    private static string StateDirectory(SecurityIdentifier sid)
    {
        return Path.Combine(AppDomain.CurrentDomain.BaseDirectory, "attention-state", sid.Value);
    }

    [DllImport("user32.dll")] private static extern IntPtr GetForegroundWindow();
    [DllImport("user32.dll")] private static extern uint GetWindowThreadProcessId(IntPtr hwnd, out uint pid);
    [DllImport("user32.dll")] private static extern bool IsWindowVisible(IntPtr hwnd);
    [DllImport("user32.dll")] private static extern bool IsIconic(IntPtr hwnd);
    [DllImport("user32.dll")] private static extern int GetWindowLong(IntPtr hwnd, int index);
    [DllImport("user32.dll")] private static extern int SetWindowLong(IntPtr hwnd, int index, int value);
    [DllImport("user32.dll")] private static extern bool GetWindowRect(IntPtr hwnd, out Rect rect);
    [DllImport("user32.dll")] private static extern IntPtr GetProcessWindowStation();
    [DllImport("user32.dll")] private static extern IntPtr GetThreadDesktop(uint thread);
    [DllImport("user32.dll")] private static extern IntPtr OpenInputDesktop(uint flags, bool inherit, uint access);
    [DllImport("user32.dll")] private static extern bool CloseDesktop(IntPtr desktop);
    [DllImport("user32.dll", CharSet = CharSet.Unicode)] private static extern bool GetUserObjectInformation(
        IntPtr handle, int index, StringBuilder value, uint size, out uint required);
    [DllImport("kernel32.dll")] private static extern uint GetCurrentThreadId();
    [DllImport("kernel32.dll", CharSet = CharSet.Unicode)] private static extern void GetStartupInfo(out StartupInfo info);

    [StructLayout(LayoutKind.Sequential)]
    private struct Rect { internal int Left, Top, Right, Bottom; }
    [StructLayout(LayoutKind.Sequential)]
    private struct StartupInfo
    {
        internal int Size;
        internal IntPtr Reserved, Desktop, Title;
        internal int X, Y, XSize, YSize, XCount, YCount, Fill, Flags;
        internal short ShowWindow, ReservedSize;
        internal IntPtr Reserved2, StdInput, StdOutput, StdError;
    }

    private struct DesktopContext
    {
        internal bool InteractiveStation, ProcessDefault, InputDefault, SameDesktop;

        internal bool IsOperatorDesktop
        {
            get { return InteractiveStation && ProcessDefault && InputDefault && SameDesktop; }
        }

        internal static DesktopContext Read()
        {
            string station = ObjectName(GetProcessWindowStation());
            string desktop = ObjectName(GetThreadDesktop(GetCurrentThreadId()));
            IntPtr inputDesktop = OpenInputDesktop(0, false, 1);
            string input;
            try { input = ObjectName(inputDesktop); }
            finally { if (inputDesktop != IntPtr.Zero) CloseDesktop(inputDesktop); }
            return new DesktopContext {
                InteractiveStation = IsName(station, "WinSta0"),
                ProcessDefault = IsName(desktop, "Default"),
                InputDefault = IsName(input, "Default"),
                SameDesktop = desktop != null && IsName(input, desktop)
            };
        }

        private static bool IsName(string actual, string expected)
        {
            return string.Equals(actual, expected, StringComparison.OrdinalIgnoreCase);
        }

        private static string ObjectName(IntPtr handle)
        {
            if (handle == IntPtr.Zero) return null;
            var name = new StringBuilder(128);
            uint required;
            return GetUserObjectInformation(handle, 2, name, 256, out required) ? name.ToString() : null;
        }
    }

    private sealed class Banner : Form
    {
        protected override bool ShowWithoutActivation { get { return true; } }
        protected override CreateParams CreateParams
        {
            get
            {
                var parameters = base.CreateParams;
                parameters.ExStyle |= 0x08000000; // WS_EX_NOACTIVATE at the first show.
                return parameters;
            }
        }

        internal void AllowExplicitFocus()
        {
            const int extendedStyle = -20;
            SetWindowLong(Handle, extendedStyle, GetWindowLong(Handle, extendedStyle) & ~0x08000000);
        }
    }

    private static int ProbeStateDirectory(SecurityIdentifier sid)
    {
        string directory = StateDirectory(sid);
        bool exists = Directory.Exists(directory);
        string parent = directory;
        while (!Directory.Exists(parent)) parent = Path.GetDirectoryName(parent);
        // Request a handle with the necessary directory right only; create no file or directory.
        using (var handle = CreateFile(parent, exists ? 2U : 4U, 7, IntPtr.Zero,
                                       3, 0x02000000, IntPtr.Zero))
            return handle.IsInvalid ? StorageFailure : 0;
    }
    private static readonly Regex Id = new Regex(@"\A[A-Za-z0-9._-]{1,128}\z", RegexOptions.CultureInvariant);
    private static readonly Dictionary<string, string> Reasons = new Dictionary<string, string>(StringComparer.Ordinal)
    {
        {"unlock", "Требуется разблокировать устройство."},
        {"vpn", "Требуется внимание к VPN."},
        {"confirm", "Требуется подтверждение."},
        {"attention", "Требуется ваше внимание."},
        {"manual", "Ручная проверка звукового сигнала."}
    };

    [STAThread]
    private static int Main(string[] args)
    {
        try
        {
            var sid = WindowsIdentity.GetCurrent().User;
            var test = Environment.GetEnvironmentVariable("ATTENTION_SILENT_TEST");
            Guid testId;
            if (test != null && !Guid.TryParseExact(test, "N", out testId)) return 2;
            var session = Process.GetCurrentProcess().SessionId;
            string scope = "Attention.v1." + sid.Value + "." + session + (test == null ? "" : "." + test);
            var app = Application.ExecutablePath;
            if (args.Length == 1 && args[0] == "--worker")
            {
                return RunWorker(scope, sid, test);
            }
            if (test != null && args.Length == 1 && args[0] == "--probe-state") return ProbeStateDirectory(sid);
            if (test != null && args.Length == 1 && args[0] == "--probe-input-desktop")
                return DesktopContext.Read().IsOperatorDesktop ? 0 : DesktopFailure;
            string request;
            if (args.Length == 0) request = "alert manual " + Guid.NewGuid().ToString("N");
            else if ((args.Length == 4 || (args.Length == 5 && args[4] == "--live")) &&
                     args[0] == "--alert" && args[2] == "--id" &&
                     args[1] != "manual" && Reasons.ContainsKey(args[1]) && Id.IsMatch(args[3]))
                request = (args.Length == 5 ? "live " : "alert ") + args[1] + " " + args[3];
            else if (args.Length == 3 && args[0] == "--stop" && args[1] == "--id" && Id.IsMatch(args[2]))
                request = "stop " + args[2];
            else if (args.Length == 3 && args[0] == "--renew" && args[1] == "--id" && Id.IsMatch(args[2]))
                return Send(app, scope, "renew " + args[2], false);
            else if (test != null && args.Length == 1 &&
                     Array.IndexOf(new[] {"--test-active", "--test-hold", "--test-paused", "--test-release",
                                          "--test-plays", "--test-loops", "--test-desktop-audio", "--test-close",
                                          "--test-hold-ledger", "--test-ledger-paused", "--test-release-ledger"}, args[0]) >= 0)
                request = args[0].Substring(2);
            else return 2;
            return Send(app, scope, request);
        }
        catch { return 1; } // Command line data never goes to diagnostics or UI.
    }

    private static int Send(string app, string scope, string request, bool startWorker = true)
    {
        var clock = Stopwatch.StartNew();
        long nextSpawn = 0;
        Process starter = null;
        bool connected = false;
        try
        {
            while (clock.ElapsedMilliseconds < (startWorker ? 7000 : 1000))
            {
                try
                {
                    using (var pipe = new NamedPipeClientStream(".", scope, PipeDirection.InOut, PipeOptions.Asynchronous))
                    {
                        pipe.Connect(200);
                        connected = true;
                        byte[] message = Encoding.ASCII.GetBytes(request);
                        pipe.Write(message, 0, message.Length);
                        byte[] response = Read(pipe, 8, 5500);
                        if (response.Length == 1) return response[0];
                    }
                }
                catch (TimeoutException) { }
                catch (IOException) { }
                catch (UnauthorizedAccessException) { if (!startWorker) return IpcFailure; throw; }
                if (starter != null && starter.HasExited)
                {
                    int code = starter.ExitCode;
                    starter.Dispose();
                    starter = null;
                    if (code >= StorageFailure && code <= AudioFailure) return code;
                }
                if (startWorker && starter == null && clock.ElapsedMilliseconds >= nextSpawn)
                {
                    var start = new ProcessStartInfo(app, "--worker") { UseShellExecute = false };
                    // A WinExe needs no console switch. The first Show must not inherit SW_HIDE.

                    starter = Process.Start(start);
                    nextSpawn = clock.ElapsedMilliseconds + 1000;
                }
            }
            if (startWorker || connected) return IpcFailure;
            Mutex worker;
            try
            {
                if (!Mutex.TryOpenExisting("Local\\" + scope, out worker)) return NoLiveLease;
                worker.Dispose();
                return IpcFailure;
            }
            catch (UnauthorizedAccessException) { return IpcFailure; }
        }
        finally { if (starter != null) starter.Dispose(); }
    }

    private static int RunWorker(string scope, SecurityIdentifier sid, string test)
    {
        bool elected;
        using (var singleton = new Mutex(true, "Local\\" + scope, out elected))
        {
            if (!elected) return 0;
            try
            {
                string state = Path.Combine(StateDirectory(sid),
                    test == null ? Process.GetCurrentProcess().SessionId.ToString(CultureInfo.InvariantCulture) : "test-" + test);
                Application.EnableVisualStyles();
                Worker host;
                try { host = new Worker(scope, sid, state, test); }
                catch (IOException) { return StorageFailure; }
                catch (UnauthorizedAccessException) { return StorageFailure; }
                catch (System.ComponentModel.Win32Exception) { return DesktopFailure; }
                using (host) Application.Run(host);
                return host.WorkerExit;
            }
            finally { singleton.ReleaseMutex(); }
        }
    }

    private static byte[] Read(Stream stream, int limit, int timeout)
    {
        var bytes = new byte[limit];
        var pending = stream.BeginRead(bytes, 0, bytes.Length, null, null);
        int length;
        using (var ready = pending.AsyncWaitHandle)
        {
            if (!ready.WaitOne(timeout)) throw new TimeoutException();
            length = stream.EndRead(pending);
        }
        Array.Resize(ref bytes, length);
        return bytes;
    }

    private sealed class Worker : ApplicationContext
    {
        private readonly Control dispatch = new Control();
        private readonly System.Windows.Forms.Timer timer = new System.Windows.Forms.Timer();
        private readonly System.Threading.Timer leaseWatchdog;
        private readonly Stopwatch clock = Stopwatch.StartNew();
        private readonly HashSet<string> seen = new HashSet<string>(StringComparer.Ordinal);
        private readonly string statePrefix;
        private FileStream state;
        private DateTime ledgerDay;
        private readonly bool quiet;
        private readonly string bannerProbe;
        private readonly string bannerClosedProbe;
        private sealed class Alert
        {
            internal string Id;
            internal Form Window;
            internal SoundPlayer Player;
            internal bool Live;
            internal long Deadline;
            internal readonly TaskCompletionSource<int> Result = new TaskCompletionSource<int>();
        }

        private readonly object gate = new object();
        private readonly object ledgerGate = new object();
        private int pendingLedger;
        private bool exiting;
        private readonly ManualResetEventSlim testLedgerRelease = new ManualResetEventSlim();
        private int holdNextLedger;
        private volatile bool ledgerPaused;
        private readonly ManualResetEventSlim testRelease = new ManualResetEventSlim();
        private bool holdNext;
        private bool paused;
        private int plays;
        private int loops;
        private Alert active;
        private long lastRequest;
        private NamedPipeServerStream listener;
        private readonly object listenerLock = new object();
        private bool closing;
        internal int WorkerExit;

        internal Worker(string scope, SecurityIdentifier sid, string file, string test)
        {
            quiet = test != null;
            if (quiet && Environment.GetEnvironmentVariable("ATTENTION_TEST_VISIBLE") == "1")
            {
                bannerProbe = file + ".window.txt";
                bannerClosedProbe = file + ".closed.txt";
            }
            statePrefix = file;
            Directory.CreateDirectory(Path.GetDirectoryName(file));
            OpenLedger(DateTime.UtcNow.Date);
            var handle = dispatch.Handle;
            leaseWatchdog = new System.Threading.Timer(CheckLiveExpiry, null, Timeout.Infinite, Timeout.Infinite);
            timer.Interval = 80;
            timer.Tick += Tick;
            timer.Start();
            var ipc = new Thread(delegate() { Listen(scope, sid); });
            ipc.IsBackground = true;
            ipc.Start();
        }

        private string LedgerPath(DateTime day)
        {
            return statePrefix + "-" + day.ToString("yyyyMMdd", CultureInfo.InvariantCulture) + ".bin";
        }

        private void LoadLedger(Stream ledger)
        {
            var hash = new byte[32];
            while (ledger.Read(hash, 0, hash.Length) == hash.Length)
                seen.Add(Convert.ToBase64String(hash));
        }

        private void OpenLedger(DateTime day)
        {
            var yesterday = day.AddDays(-1);
            if (state != null) state.Dispose();
            state = null;
            seen.Clear();
            if (File.Exists(LedgerPath(yesterday)))
                using (var prior = File.OpenRead(LedgerPath(yesterday))) LoadLedger(prior);
            state = new FileStream(LedgerPath(day), FileMode.OpenOrCreate, FileAccess.ReadWrite, FileShare.Read);
            LoadLedger(state);
            state.SetLength(state.Position - state.Position % 32L);
            state.Seek(0, SeekOrigin.End);
            ledgerDay = day;
            string prefix = Path.GetFileName(statePrefix) + "-";
            foreach (string file in Directory.EnumerateFiles(Path.GetDirectoryName(statePrefix), prefix + "*.bin"))
            {
                var name = Path.GetFileNameWithoutExtension(file);
                DateTime date;
                if (name.StartsWith(prefix, StringComparison.Ordinal) &&
                    DateTime.TryParseExact(name.Substring(prefix.Length), "yyyyMMdd", CultureInfo.InvariantCulture,
                                           DateTimeStyles.None, out date) && date < yesterday)
                    File.Delete(file);
            }
        }

        private void Listen(string scope, SecurityIdentifier sid)
        {
            var protection = new PipeSecurity();
            protection.SetAccessRuleProtection(true, false);
            protection.AddAccessRule(new PipeAccessRule(new SecurityIdentifier(WellKnownSidType.NetworkSid, null),
                                                       PipeAccessRights.FullControl, AccessControlType.Deny));
            protection.AddAccessRule(new PipeAccessRule(sid, PipeAccessRights.FullControl, AccessControlType.Allow));
            while (true)
            {
                NamedPipeServerStream pipe = null;
                try
                {
                    pipe = new NamedPipeServerStream(scope, PipeDirection.InOut, 16, PipeTransmissionMode.Message,
                            PipeOptions.Asynchronous, 512, 512, protection);
                    lock (listenerLock)
                    {
                        if (closing) return;
                        listener = pipe;
                    }
                    pipe.WaitForConnection();
                    var accepted = pipe;
                    pipe = null;
                    ThreadPool.QueueUserWorkItem(delegate { Reply(accepted); });
                }
                catch (Exception error)
                {
                    lock (listenerLock) if (closing) return;
                    if (!(error is IOException) && !(error is InvalidOperationException))
                    {
                        WorkerExit = IpcFailure;
                        try { dispatch.BeginInvoke(new Action(ExitThread)); } catch (InvalidOperationException) { }
                        return;
                    }
                    Thread.Sleep(20);
                }
                finally
                {
                    lock (listenerLock) listener = null;
                    if (pipe != null) pipe.Dispose();
                }
            }
        }

        private void Reply(NamedPipeServerStream pipe)
        {
            using (pipe)
            {
                try
                {
                    byte[] bytes = Read(pipe, 512, 1500);
                    if (!pipe.IsMessageComplete || bytes.Length == 0) return;
                    pipe.WriteByte((byte)HandleRequest(Encoding.ASCII.GetString(bytes)));
                }
                catch (IOException) { }
                catch (TimeoutException) { }
                catch (ObjectDisposedException) { }
            }
        }

        private int HandleRequest(string request)
        {
            if (quiet && request == "test-desktop-audio")
                return (int)dispatch.Invoke(new Func<int>(ProbeDesktopAudio));
            Task<int> pending;
            int response = Accept(request, out pending);
            if (pending == null) return response;
            if (pending.Wait(4500)) return pending.Result;
            lock (gate)
            {
                if (pending.IsCompleted) return pending.Result;
                if (active != null && active.Result.Task == pending)
                {
                    active.Result.TrySetResult(1);
                    Dismiss(active);
                }
                return 1;
            }
        }

        private int Accept(string request, out Task<int> pending)
        {
            pending = null;
            var parts = request.Split(' ');
            if (parts[0] == "renew" || (quiet && parts[0].StartsWith("test-", StringComparison.Ordinal)))
            {
                lock (gate)
                {
                    if (exiting) return IpcFailure;
                    return parts[0] == "renew" ? Renew(parts) : HandleTestRequest(request);
                }
            }

            bool stop = parts.Length == 2 && parts[0] == "stop" && Id.IsMatch(parts[1]);
            bool live = parts[0] == "live";
            bool alert = parts.Length == 3 && (parts[0] == "alert" || (live && parts[1] != "manual")) &&
                         Reasons.ContainsKey(parts[1]) && Id.IsMatch(parts[2]);
            if (!stop && !alert) return 2;
            var token = parts[stop ? 1 : 2];

            lock (gate)
            {
                if (exiting) return IpcFailure;
                // Admission already persisted this ID. Stop it without waiting for unrelated writes.
                if (stop && active != null && active.Id == token)
                {
                    Dismiss(active);
                    return 0;
                }
                pendingLedger++;
            }
            try
            {
                // Preserve ledger order through admission without blocking renew or expiry on disk.
                lock (ledgerGate)
                {
                    bool duplicate;
                    if (!Remember(token, out duplicate)) return 1;
                    lock (gate)
                    {
                        if (exiting) return IpcFailure;
                        lastRequest = clock.ElapsedMilliseconds;
                        Expire();
                        if (stop)
                        {
                            if (active != null && active.Id == token) Dismiss(active);
                            return 0;
                        }
                        if (duplicate)
                        {
                            if (active != null && active.Id == token) pending = active.Result.Task;
                            return 0;
                        }
                        if (active == null) pending = Admit(token, parts[1], live);
                        return 0;
                    }
                }
            }
            finally
            {
                lock (gate) pendingLedger--;
            }
        }

        private int Renew(string[] parts)
        {
            if (parts.Length != 2 || !Id.IsMatch(parts[1])) return 2;
            Expire();
            if (active == null || !active.Live || active.Id != parts[1] || !active.Result.Task.IsCompleted)
                return NoLiveLease;
            ExtendLive(active);
            return 0;
        }

        private int HandleTestRequest(string request)
        {
            lastRequest = clock.ElapsedMilliseconds;
            if (request == "test-active") return active == null ? 0 : 7;
            if (request == "test-hold") { testRelease.Reset(); holdNext = true; return 0; }
            if (request == "test-paused") return paused ? 8 : 0;
            if (request == "test-release") { testRelease.Set(); return 0; }
            if (request == "test-plays") return plays;
            if (request == "test-loops") return loops;
            if (request == "test-hold-ledger")
            {
                testLedgerRelease.Reset();
                Interlocked.Exchange(ref holdNextLedger, 1);
                return 0;
            }
            if (request == "test-ledger-paused") return ledgerPaused ? 8 : 0;
            if (request == "test-release-ledger") { testLedgerRelease.Set(); return 0; }
            if (request == "test-close")
            {
                if (active != null) Dismiss(active);
                return 0;
            }
            return 2;
        }

        private bool Remember(string token, out bool duplicate)
        {
            duplicate = false;
            try
            {
                if (state == null || ledgerDay != DateTime.UtcNow.Date) OpenLedger(DateTime.UtcNow.Date);
                // The original ID stays in memory only. Persist consumption before admission.
                byte[] hash;
                using (var sha = SHA256.Create()) hash = sha.ComputeHash(Encoding.ASCII.GetBytes(token));
                var digest = Convert.ToBase64String(hash);
                duplicate = seen.Contains(digest);
                if (duplicate) return true;
                long offset = state.Position;
                try
                {
                    if (quiet && Interlocked.Exchange(ref holdNextLedger, 0) == 1)
                    {
                        ledgerPaused = true;
                        try { testLedgerRelease.Wait(12000); }
                        finally { ledgerPaused = false; }
                    }
                    state.Write(hash, 0, hash.Length);
                    state.Flush(true);
                    seen.Add(digest);
                    return true;
                }
                catch (IOException)
                {
                    state.SetLength(offset);
                    state.Position = offset;
                    return false;
                }
            }
            catch (IOException) { return false; }
            catch (UnauthorizedAccessException) { return false; }
        }

        private Task<int> Admit(string token, string reason, bool live)
        {
            var admitted = new Alert { Id = token, Live = live, Deadline = clock.ElapsedMilliseconds + 5000 };
            active = admitted;
            try { dispatch.BeginInvoke(new Action(delegate { Start(admitted, reason); })); }
            catch (InvalidOperationException)
            {
                admitted.Result.TrySetResult(1);
                Dismiss(admitted);
            }
            return admitted.Result.Task;
        }

        private void Start(Alert alert, string reason)
        {
            int durationMs = reason == "manual" ? 3500 : LimitSeconds * 1000;
            SoundPlayer player = null;
            Form form = null;
            bool waiting;
            lock (gate)
            {
                if (active != alert) return;
                waiting = quiet && holdNext;
                holdNext = false;
                paused = waiting;
            }
            try
            {
                if (waiting)
                {
                    testRelease.Wait(6500);
                }
                lock (gate) if (active != alert) return;
                if (!quiet)
                {
                    try
                    {
                        int waveMs = alert.Live ? LiveCycleMs : durationMs;
                        player = new SoundPlayer(new MemoryStream(Wave(waveMs), false));
                        player.Load();
                    }
                    catch { Fail(alert, AudioFailure); return; }
                }
                if (!quiet || bannerProbe != null)
                {
                    try
                    {
                        form = CreateWindow(reason, delegate { lock (gate) Dismiss(alert); });
                        lock (gate) if (active != alert) return;
                        IntPtr foreground = bannerProbe == null ? IntPtr.Zero : GetForegroundWindow();
                        form.Show();
                        ((Banner)form).AllowExplicitFocus();
                        if (bannerProbe != null) RecordWindow(form, foreground);
                    }
                    catch { Fail(alert, DesktopFailure); return; }
                }

                // Linearization with stop. Window creation and sound preparation do not own this lock.
                lock (gate)
                {
                    Expire();
                    if (active != alert) return;
                    if (player != null)
                    {
                        if (alert.Live) player.PlayLooping();
                        else player.Play();
                    }
                    else
                    {
                        plays++;
                        if (alert.Live) loops++;
                    }
                    alert.Player = player;
                    alert.Window = form;
                    player = null;
                    form = null;
                    if (alert.Live) ExtendLive(alert);
                    else alert.Deadline = clock.ElapsedMilliseconds + durationMs;
                    alert.Result.TrySetResult(0);
                }
            }
            catch
            {
                Fail(alert, AudioFailure);
            }
            finally
            {
                if (player != null) DisposeSound(player);
                if (form != null && !form.IsDisposed) form.Dispose();
                if (waiting) lock (gate) paused = false;
            }
        }

        private static Form CreateWindow(string reason, Action dismiss)
        {
            var area = Screen.PrimaryScreen.WorkingArea;
            var window = new Banner
            {
                Text = "Внимание", StartPosition = FormStartPosition.Manual,
                FormBorderStyle = FormBorderStyle.FixedDialog, MaximizeBox = false, MinimizeBox = false,
                TopMost = true, AutoScaleMode = AutoScaleMode.Dpi, BackColor = Color.FromArgb(245, 248, 255)
            };
            window.Size = new Size(Math.Min(area.Width, 680), Math.Min(area.Height, 275));
            window.Location = new Point(area.Left + (area.Width - window.Width) / 2,
                                        area.Top + (area.Height - window.Height) / 2);
            var layout = new TableLayoutPanel { Dock = DockStyle.Fill, Padding = new Padding(18),
                ColumnCount = 1, RowCount = 3 };
            layout.ColumnStyles.Add(new ColumnStyle(SizeType.Percent, 100));
            layout.RowStyles.Add(new RowStyle(SizeType.Percent, 27));
            layout.RowStyles.Add(new RowStyle(SizeType.Percent, 40));
            layout.RowStyles.Add(new RowStyle(SizeType.Percent, 33));
            layout.Controls.Add(new Label { Text = "Требуется внимание", Dock = DockStyle.Fill,
                Font = new Font(SystemFonts.MessageBoxFont.FontFamily, 21, FontStyle.Bold) }, 0, 0);
            layout.Controls.Add(new Label { Text = Reasons[reason], Dock = DockStyle.Fill,
                Font = new Font(SystemFonts.MessageBoxFont.FontFamily, 15), TextAlign = ContentAlignment.MiddleLeft }, 0, 1);
            var button = new Button { Text = "Остановить звук", Dock = DockStyle.Fill, FlatStyle = FlatStyle.Flat,
                BackColor = Color.FromArgb(19, 63, 117), ForeColor = Color.White, UseVisualStyleBackColor = false,
                Font = new Font(SystemFonts.MessageBoxFont.FontFamily, 14, FontStyle.Bold) };
            button.Click += delegate { dismiss(); };
            window.CancelButton = button;
            layout.Controls.Add(button, 0, 2);
            window.Controls.Add(layout);
            window.FormClosed += delegate { dismiss(); };
            return window;
        }

        private void RecordWindow(Form window, IntPtr foreground)
        {
            var own = window.Handle;
            uint ownerPid;
            GetWindowThreadProcessId(own, out ownerPid);
            Rect rect;
            if (!GetWindowRect(own, out rect)) throw new IOException("Window bounds unavailable");
            var work = Screen.FromHandle(own).WorkingArea;
            StartupInfo startup;
            GetStartupInfo(out startup);
            var desktop = DesktopContext.Read();
            var foregroundAfter = GetForegroundWindow();
            File.WriteAllLines(bannerProbe, new[] {
                "session=" + Process.GetCurrentProcess().SessionId,
                "workerPid=" + Process.GetCurrentProcess().Id,
                "windowOwnerPid=" + ownerPid,
                "hwnd=" + own.ToInt64().ToString(CultureInfo.InvariantCulture),
                "startupUsesShowWindow=" + ((startup.Flags & 1) != 0),
                "startupShowWindow=" + startup.ShowWindow,
                "visible=" + IsWindowVisible(own), "iconic=" + IsIconic(own),
                "topmost=" + ((GetWindowLong(own, -20) & 8) != 0),
                "foregroundUnchanged=" + (foreground == foregroundAfter),
                "becameForeground=" + (foregroundAfter == own && foreground != own),
                "explicitFocusEnabled=" + ((GetWindowLong(own, -20) & 0x08000000) == 0),
                "interactiveStation=" + desktop.InteractiveStation,
                "processDesktopDefault=" + desktop.ProcessDefault,
                "inputDesktopDefault=" + desktop.InputDefault,
                "sameDesktop=" + desktop.SameDesktop,
                "rect=" + rect.Left + "," + rect.Top + "," + rect.Right + "," + rect.Bottom,
                "work=" + work.Left + "," + work.Top + "," + work.Right + "," + work.Bottom,
                "insideWorkArea=" + (rect.Left >= work.Left && rect.Top >= work.Top &&
                                      rect.Right <= work.Right && rect.Bottom <= work.Bottom)
            });
        }

        private static int ProbeDesktopAudio()
        {
            try
            {
                using (var window = CreateWindow("manual", delegate { }))
                    if (window.Handle == IntPtr.Zero) return DesktopFailure;
            }
            catch { return DesktopFailure; }
            try
            {
                using (var player = new SoundPlayer(new MemoryStream(Wave(3500), false))) player.Load();
                var mapper = UIntPtr.Size == 8 ? new UIntPtr(ulong.MaxValue) : new UIntPtr(uint.MaxValue);
                return waveOutGetNumDevs() > 0 && waveOutGetDevCaps(mapper, new byte[84], 84) == 0 ? 0 : AudioFailure;
            }
            catch { return AudioFailure; }
        }

        private void Fail(Alert alert, int code)
        {
            lock (gate)
            {
                alert.Result.TrySetResult(code);
                Dismiss(alert);
            }
        }

        private void ExtendLive(Alert alert)
        {
            alert.Deadline = clock.ElapsedMilliseconds + LimitSeconds * 1000;
            ScheduleLiveExpiry(alert);
        }

        private void ScheduleLiveExpiry(Alert alert)
        {
            long remaining = Math.Max(1L, alert.Deadline - clock.ElapsedMilliseconds);
            leaseWatchdog.Change(remaining, Timeout.Infinite);
        }

        private void CheckLiveExpiry(object unused)
        {
            lock (gate)
            {
                if (active == null || !active.Live || !active.Result.Task.IsCompleted) return;
                Expire();
                // A callback queued before a renew can fire against the new deadline.
                if (active != null) ScheduleLiveExpiry(active);
            }
        }

        private void Expire()
        {
            if (active != null && clock.ElapsedMilliseconds >= active.Deadline)
            {
                active.Result.TrySetResult(1);
                Dismiss(active);
            }
        }

        private void Tick(object sender, EventArgs args)
        {
            lock (gate)
            {
                if (active != null && (!active.Live || !active.Result.Task.IsCompleted)) Expire();
                if (active == null && pendingLedger == 0 &&
                    clock.ElapsedMilliseconds - lastRequest > (quiet ? 1000 : 8000)) ExitThread();
            }
        }

        private void Dismiss(Alert alert)
        {
            if (active != alert) return;
            active = null;
            if (alert.Live) leaseWatchdog.Change(Timeout.Infinite, Timeout.Infinite);
            alert.Result.TrySetResult(0);
            lastRequest = clock.ElapsedMilliseconds;
            if (alert.Player != null)
            {
                alert.Player.Stop();
                DisposeSound(alert.Player);
            }
            if (alert.Window != null)
                dispatch.BeginInvoke(new Action(delegate
                {
                    var handle = alert.Window.IsDisposed ? IntPtr.Zero : alert.Window.Handle;
                    if (!alert.Window.IsDisposed) alert.Window.Dispose();
                    if (bannerClosedProbe != null)
                        File.WriteAllText(bannerClosedProbe, "visibleAfterStop=" + IsWindowVisible(handle));
                }));
        }

        private static void DisposeSound(SoundPlayer sound)
        {
            sound.Stream.Dispose();
            sound.Dispose();
        }

        protected override void ExitThreadCore()
        {
            lock (listenerLock)
            {
                closing = true;
                if (listener != null) listener.Dispose();
            }
            timer.Stop();
            lock (gate)
            {
                exiting = true;
                if (active != null) Dismiss(active);
            }
            base.ExitThreadCore();
        }

        protected override void Dispose(bool disposing)
        {
            if (disposing)
            {
                timer.Dispose();
                leaseWatchdog.Dispose();
                lock (ledgerGate) if (state != null) state.Dispose();
                dispatch.Dispose();
            }
            base.Dispose(disposing);
        }
    }

    internal static byte[] Wave(int durationMs)
    {
        const int rate = 22050, period = rate * LiveCycleMs / 1000, ramp = 661;
        int[] starts = { 0, 7056, 25578, 31531, 38367 };
        int[] lengths = { 3748, 4190, 2646, 2646, 3748 };
        int[] registers = { 510, 895, 730, 510, 895 };
        int samples = rate * durationMs / 1000;
        using (var buffer = new MemoryStream())
        using (var writer = new BinaryWriter(buffer))
        {
            writer.Write(Encoding.ASCII.GetBytes("RIFF"));
            writer.Write(36 + samples * 2);
            writer.Write(Encoding.ASCII.GetBytes("WAVEfmt "));
            writer.Write(16); writer.Write((short)1); writer.Write((short)1);
            writer.Write(rate); writer.Write(rate * 2); writer.Write((short)2); writer.Write((short)16);
            writer.Write(Encoding.ASCII.GetBytes("data")); writer.Write(samples * 2);
            for (int i = 0; i < samples; i++)
            {
                int position = i % period;
                double value = 0;
                for (int burst = 0; burst < starts.Length; burst++)
                {
                    int offset = position - starts[burst];
                    if (offset < 0 || offset >= lengths[burst]) continue;
                    int edge = Math.Min(samples - 1 - i, Math.Min(offset, lengths[burst] - 1 - offset));
                    double fade = Math.Min(1, edge / (double)ramp);
                    double envelope = 0.5 - 0.5 * Math.Cos(Math.PI * fade);
                    value = 0.38 * short.MaxValue * envelope * Math.Sin(2 * Math.PI * registers[burst] * offset / rate);
                    break;
                }
                writer.Write((short)Math.Round(value));
            }
            return buffer.ToArray();
        }
    }
}
