// The one file people get. The program's files follow this one as a zip, then a 32-byte
// SHA-256 of that zip, its length (8 bytes) and MAGIC (see scripts/build_desktop.py).
// Stage the complete package first. Only the program's own entries switch versions;
// personal files and sibling folders never move.
//
//   /dir=<folder>  install there    /quiet  no window, no shortcuts, do not open the program
//
// The same program without the zip is installed as app\uninstall.exe. It copies itself to the
// temporary folder first, because a running program cannot delete its own folder.
//
//   /quiet  ask nothing    /keys  also delete the saved keys
using System;
using System.ComponentModel;
using System.Diagnostics;
using System.Drawing;
using System.IO;
using System.IO.Compression;
using System.Linq;
using System.Runtime.InteropServices;
using System.Runtime.InteropServices.ComTypes;
using System.Security.Cryptography;
using System.Text;
using System.Threading;
using System.Windows.Forms;
using Microsoft.Win32;

static class Setup
{
    const string Name = "短视频工作台";
    const string Magic = "SVSETUP1";
    const string CloseFirst = "请先关掉正在开着的" + Name + "，再试一次。如果片子还在做，等它做完。";

    const string RegistryKey = @"Software\Microsoft\Windows\CurrentVersion\Uninstall\ShortVideoStudio";
    // Everything this program puts in its folder. Anything else there belongs to the person.
    static readonly string[] Ours = { "app", "bin", "runtime", Name + ".exe" };

    class Problem : Exception { public Problem(string text) : base(text) { } }

    // Part of a file, as a stream of its own.
    class Part : Stream
    {
        readonly Stream file; readonly long start, length; long at;
        public Part(Stream file, long start, long length) { this.file = file; this.start = start; this.length = length; }
        public override int Read(byte[] buffer, int offset, int count)
        {
            file.Position = start + at;
            int n = file.Read(buffer, offset, (int)Math.Min(count, Math.Max(0, length - at)));
            at += n;
            return n;
        }
        public override long Seek(long offset, SeekOrigin origin)
        {
            return at = offset + (origin == SeekOrigin.Begin ? 0 : origin == SeekOrigin.Current ? at : length);
        }
        public override long Position { get { return at; } set { at = value; } }
        public override long Length { get { return length; } }
        public override bool CanRead { get { return true; } }
        public override bool CanSeek { get { return true; } }
        public override bool CanWrite { get { return false; } }
        public override void Flush() { }
        public override void SetLength(long value) { throw new NotSupportedException(); }
        public override void Write(byte[] buffer, int offset, int count) { throw new NotSupportedException(); }
    }

    static void Install(string target, Action<int, string> progress)
    {
        using (var gate = new Mutex(false, @"Local\ShortVideoStudio-Install"))
        {
            try { if (!gate.WaitOne(0)) throw new Problem("已有安装程序在运行。"); }
            catch (AbandonedMutexException) { } // the previous installer stopped mid-update
            try { InstallLocked(target, progress); }
            finally { gate.ReleaseMutex(); }
        }
    }

    const string UpdatePrefix = ".sv-update-";

    static bool Exists(string path) { return File.Exists(path) || Directory.Exists(path); }

    static void Move(string source, string dest)
    {
        for (int i = 0; ; i++)
        {
            try
            {
                if (File.Exists(source)) File.Move(source, dest);
                else Directory.Move(source, dest);
                return;
            }
            catch (IOException)
            {
                // A virus scanner may briefly hold a newly extracted file.
                if (i >= 20 || Exists(dest) || !Exists(source)) throw;
                Thread.Sleep(500);
            }
        }
    }

    // Until pending is renamed to committed, put each old entry back. A second
    // interruption is safe: a restored entry has no copy left under previous.
    static void RollBack(string target, string work)
    {
        foreach (string name in Ours.Reverse())
        {
            string current = Path.Combine(target, name);
            string previous = Path.Combine(work, "previous", name);
            string next = Path.Combine(work, "next", name);
            bool added = File.Exists(Path.Combine(work, "added-" + name));
            if (!Exists(previous) && !added) continue;
            if (Exists(current) && !Exists(next)) Move(current, next);
            if (Exists(previous)) Move(previous, current);
        }
    }

    static void Recover(string target)
    {
        foreach (var dir in new DirectoryInfo(target).GetDirectories(UpdatePrefix + "*"))
        {
            Guid id;
            if ((dir.Attributes & FileAttributes.ReparsePoint) != 0 ||
                !Guid.TryParseExact(dir.Name.Substring(UpdatePrefix.Length), "N", out id)) continue;
            string pending = Path.Combine(dir.FullName, "pending");
            string marker = File.Exists(pending) ? pending : Path.Combine(dir.FullName, "committed");
            if (!File.Exists(marker) || File.ReadAllText(marker) != Magic + ":" + dir.Name) continue;
            if (marker == pending) RollBack(target, dir.FullName);
            Remove(dir.FullName);
        }
    }

    static void InstallLocked(string target, Action<int, string> progress)
    {
        using (var file = File.OpenRead(Application.ExecutablePath))
        {
            progress(0, "正在检查安装文件…");
            const string broken = "安装文件不完整，多半是没传完。请重新下载或重新发送一次。";
            var tail = new byte[48];
            if (file.Length < tail.Length) throw new Problem(broken);
            file.Seek(-tail.Length, SeekOrigin.End);
            for (int n = 0; n < tail.Length; ) n += file.Read(tail, n, tail.Length - n);
            long size = BitConverter.ToInt64(tail, 32);
            long start = file.Length - tail.Length - size;
            if (Encoding.ASCII.GetString(tail, 40, 8) != Magic || size <= 0 || start <= 0) throw new Problem(broken);
            using (var sha = SHA256.Create())
                if (!sha.ComputeHash(new BufferedStream(new Part(file, start, size), 1 << 20)).SequenceEqual(tail.Take(32)))
                    throw new Problem(broken);

            Directory.CreateDirectory(target);
            RefuseWhileOpen(target);
            Recover(target);
            if (Directory.EnumerateFileSystemEntries(target).Any() && !IsInstalled(target))
                throw new Problem("这个文件夹里有别的东西，不能装在这里：\n" + target);
            string work = Path.Combine(target, UpdatePrefix + Guid.NewGuid().ToString("N"));
            string pending = Path.Combine(work, "pending");
            string fresh = Path.Combine(work, "next"), old = Path.Combine(work, "previous");
            Directory.CreateDirectory(work);
            File.WriteAllText(pending, Magic + ":" + Path.GetFileName(work));
            try
            {
                Directory.CreateDirectory(old);
                using (var zip = new ZipArchive(new Part(file, start, size), ZipArchiveMode.Read))
                {
                    long needed = zip.Entries.Sum(e => e.Length), done = 0;
                    var drive = new DriveInfo(Path.GetPathRoot(target));
                    if (drive.AvailableFreeSpace < needed + 200000000)
                        throw new Problem("磁盘空间不够，需要约 " + (needed / 1000000 + 200) + " MB。");
                    foreach (var entry in zip.Entries)
                    {
                        string path = Path.GetFullPath(Path.Combine(fresh, entry.FullName));
                        if (!path.StartsWith(fresh + Path.DirectorySeparatorChar, StringComparison.Ordinal)) throw new Problem(broken);
                        Directory.CreateDirectory(Path.GetDirectoryName(path));
                        entry.ExtractToFile(path, true);
                        if (new FileInfo(path).Length != entry.Length) throw new Problem("有文件没写完整，请再装一次。");
                        done += entry.Length;
                        progress((int)(done * 100 / Math.Max(1, needed)), "正在安装…");
                    }
                }
                if (!IsInstalled(fresh) || !Ours.All(n => Exists(Path.Combine(fresh, n)))) throw new Problem(broken);
                RefuseWhileOpen(target);
                foreach (string name in Ours)
                {
                    string current = Path.Combine(target, name);
                    if (Exists(current)) Move(current, Path.Combine(old, name));
                    else File.WriteAllText(Path.Combine(work, "added-" + name), "");
                    Move(Path.Combine(fresh, name), current);
                }
                File.Move(pending, Path.Combine(work, "committed"));
            }
            catch
            {
                // Keep the transaction if rollback itself fails, for the next run.
                RollBack(target, work);
                Remove(work);
                throw;
            }
            try { Remove(work); } catch (IOException) { } catch (UnauthorizedAccessException) { }
        }
    }

    // Windows would let the folder be moved away under a running copy, which may be filming.
    static void RefuseWhileOpen(string dir)
    {
        string running = Path.Combine(dir, "runtime", "python.exe");
        if (!File.Exists(running)) return;
        try { using (File.Open(running, FileMode.Open, FileAccess.ReadWrite, FileShare.None)) { } }
        catch (IOException) { throw new Problem(CloseFirst); }
    }

    static void Remove(string folder)
    {
        if (Directory.Exists(folder)) Directory.Delete(folder, true);
    }

    [ComImport, Guid("00021401-0000-0000-C000-000000000046")] class ShellLink { }
    [ComImport, InterfaceType(ComInterfaceType.InterfaceIsIUnknown), Guid("000214F9-0000-0000-C000-000000000046")]
    interface IShellLinkW
    {
        void GetPath([Out, MarshalAs(UnmanagedType.LPWStr)] StringBuilder a, int b, IntPtr c, uint d);
        void GetIDList(out IntPtr a);
        void SetIDList(IntPtr a);
        void GetDescription(IntPtr a, int b);
        void SetDescription([MarshalAs(UnmanagedType.LPWStr)] string a);
        void GetWorkingDirectory(IntPtr a, int b);
        void SetWorkingDirectory([MarshalAs(UnmanagedType.LPWStr)] string a);
        void GetArguments(IntPtr a, int b);
        void SetArguments([MarshalAs(UnmanagedType.LPWStr)] string a);
        void GetHotkey(out short a);
        void SetHotkey(short a);
        void GetShowCmd(out int a);
        void SetShowCmd(int a);
        void GetIconLocation(IntPtr a, int b, out int c);
        void SetIconLocation([MarshalAs(UnmanagedType.LPWStr)] string a, int b);
        void SetRelativePath([MarshalAs(UnmanagedType.LPWStr)] string a, uint b);
        void Resolve(IntPtr a, uint b);
        void SetPath([MarshalAs(UnmanagedType.LPWStr)] string a);
    }

    static void Shortcut(string folder, string exe)
    {
        var link = (IShellLinkW)new ShellLink();
        link.SetPath(exe);
        link.SetWorkingDirectory(Path.GetDirectoryName(exe));
        ((IPersistFile)link).Save(Path.Combine(folder, Name + ".lnk"), true);
    }

    static string[] ShortcutFolders()
    {
        return new[] { Environment.GetFolderPath(Environment.SpecialFolder.DesktopDirectory),
                       Environment.GetFolderPath(Environment.SpecialFolder.Programs) };
    }

    static void Register(string dir)
    {
        string remover = "\"" + Path.Combine(dir, "app", "uninstall.exe") + "\"";
        using (var key = Registry.CurrentUser.CreateSubKey(RegistryKey))
        {
            key.SetValue("DisplayName", Name);
            key.SetValue("DisplayVersion", File.ReadAllText(Path.Combine(dir, "app", "version.txt")).Trim());
            key.SetValue("Publisher", "ai-shortVideo-pipeline");
            key.SetValue("DisplayIcon", Path.Combine(dir, Name + ".exe"));
            key.SetValue("InstallLocation", dir);
            key.SetValue("UninstallString", remover);
            key.SetValue("QuietUninstallString", remover + " /quiet");
            key.SetValue("EstimatedSize", (int)(new DirectoryInfo(dir).EnumerateFiles("*", SearchOption.AllDirectories).Sum(f => f.Length) / 1024));
            key.SetValue("NoModify", 1);
            key.SetValue("NoRepair", 1);
        }
    }

    // Same place as data_dir() in main.py.
    static string DataDir()
    {
        string set = Environment.GetEnvironmentVariable("SHORT_VIDEO_DATA");
        return string.IsNullOrEmpty(set) ? Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.UserProfile), Name) : set;
    }

    static bool IsInstalled(string dir) { return File.Exists(Path.Combine(dir, "app", "desktop", "main.py")); }

    static void Uninstall(string dir, bool keys, Action<int, string> progress)
    {
        if (!IsInstalled(dir)) throw new Problem("这里没有安装" + Name + "：\n" + dir);
        RefuseWhileOpen(dir);
        progress(10, "正在卸载…");
        // main.py is what marks an installed copy, so a removal cut short can be run again
        foreach (string name in new[] { "runtime", "bin", Name + ".exe", "app" })
        {
            string path = Path.Combine(dir, name);
            for (int i = 0; ; i++)
            {
                try
                {
                    if (File.Exists(path)) File.Delete(path); else Remove(path);
                    break;
                }
                catch (Exception e)
                {
                    if (!(e is IOException || e is UnauthorizedAccessException)) throw;
                    if (i == 20) throw new Problem("有文件正在被别的程序使用，没有删干净。重启电脑后再卸载一次：\n" + path);
                    Thread.Sleep(500);  // a virus scanner, or the first half of this program still closing
                }
            }
            progress(name == "runtime" ? 70 : 90, "正在卸载…");
        }
        foreach (string folder in ShortcutFolders())
        {
            string file = Path.Combine(folder, Name + ".lnk");
            if (File.Exists(file) && Inside(ShortcutTarget(file), dir)) File.Delete(file);
        }
        string registered;
        using (var key = Registry.CurrentUser.OpenSubKey(RegistryKey))
            registered = key == null ? null : key.GetValue("InstallLocation") as string;
        if (string.Equals(registered, dir, StringComparison.OrdinalIgnoreCase))
            Registry.CurrentUser.DeleteSubKeyTree(RegistryKey, false);
        if (Directory.Exists(dir) && !Directory.EnumerateFileSystemEntries(dir).Any()) Directory.Delete(dir);
        if (keys) File.Delete(Path.Combine(DataDir(), "keys.dat"));
    }

    static bool Inside(string path, string dir)
    {
        return path.StartsWith(dir + "\\", StringComparison.OrdinalIgnoreCase);
    }

    static string ShortcutTarget(string file)
    {
        var link = (IShellLinkW)new ShellLink();
        ((IPersistFile)link).Load(file, 0);
        var path = new StringBuilder(1024);
        link.GetPath(path, path.Capacity, IntPtr.Zero, 0);
        return path.ToString();
    }

    static Form Window(int height)
    {
        return new Form
        {
            Text = Name, ClientSize = new Size(420, height), FormBorderStyle = FormBorderStyle.FixedDialog, BackColor = Color.White,
            StartPosition = FormStartPosition.CenterScreen, ControlBox = false, Font = new Font("Microsoft YaHei UI", 11f)
        };
    }

    // Do the work behind a progress window. Returns what went wrong, or null.
    static Exception WithProgress(Action<Action<int, string>> work)
    {
        Exception failed = null;
        var form = Window(130);
        var label = new Label { Location = new Point(24, 28), Size = new Size(372, 30) };
        var bar = new ProgressBar { Location = new Point(24, 70), Size = new Size(372, 18) };
        form.Controls.AddRange(new Control[] { label, bar });
        var worker = new BackgroundWorker { WorkerReportsProgress = true };
        int last = -1;
        worker.DoWork += (s, e) => work((p, t) => { if (p != last) worker.ReportProgress(last = p, t); });
        worker.ProgressChanged += (s, e) => { bar.Value = Math.Min(100, e.ProgressPercentage); label.Text = (string)e.UserState; };
        worker.RunWorkerCompleted += (s, e) => { failed = e.Error; form.Close(); };
        form.Shown += (s, e) => worker.RunWorkerAsync();
        Application.Run(form);
        return failed;
    }

    static int Failed(string what, Exception e)
    {
        MessageBox.Show((e is Problem ? "" : what) + e.Message, Name, MessageBoxButtons.OK, MessageBoxIcon.Error);
        return 1;
    }

    // First half, from the installed folder: ask, then go on from a copy in the temporary folder.
    static int AskToUninstall(string dir, bool quiet, bool keys)
    {
        try
        {
            if (!IsInstalled(dir)) throw new Problem("这里没有安装" + Name + "：\n" + dir);
            RefuseWhileOpen(dir);
        }
        catch (Exception e) { return quiet ? 1 : Failed("没有卸载：", e); }
        if (!quiet)
        {
            var form = Window(232);
            var text = new Label { Location = new Point(24, 22), Size = new Size(372, 100),
                Text = "要卸载" + Name + "吗？\n\n做好的片子和记录会留着，在这里：\n" + DataDir() };
            var box = new CheckBox { Location = new Point(26, 130), Size = new Size(370, 30), Text = "同时删除这台电脑上保存的密钥" };
            var yes = new Button { Location = new Point(196, 178), Size = new Size(96, 36), Text = "卸载", DialogResult = DialogResult.OK };
            var no = new Button { Location = new Point(300, 178), Size = new Size(96, 36), Text = "取消", DialogResult = DialogResult.Cancel };
            form.Controls.AddRange(new Control[] { text, box, yes, no });
            form.CancelButton = no;
            form.ActiveControl = no;
            if (form.ShowDialog() != DialogResult.OK) return 0;
            keys = box.Checked;
        }
        string copy = Path.Combine(Path.GetTempPath(), "ShortVideoStudio-uninstall.exe");
        File.Copy(Application.ExecutablePath, copy, true);
        Process.Start(new ProcessStartInfo(copy, "\"/remove=" + dir + "\"" + (quiet ? " /quiet" : "") + (keys ? " /keys" : ""))
        {
            UseShellExecute = false, WorkingDirectory = Path.GetTempPath()
        });
        return 0;
    }

    static string Option(string[] args, string name)
    {
        return args.Where(a => a.StartsWith(name)).Select(a => a.Substring(name.Length)).FirstOrDefault();
    }

    [STAThread]
    static int Main(string[] args)
    {
        Application.EnableVisualStyles();
        bool quiet = args.Contains("/quiet"), keys = args.Contains("/keys");
        string remove = Option(args, "/remove=");
        if (remove != null)
        {
            if (quiet)
            {
                try { Uninstall(remove, keys, (p, t) => { }); return 0; }
                catch (Exception) { return 1; }
            }
            var problem = WithProgress(progress => Uninstall(remove, keys, progress));
            if (problem != null) return Failed("没有卸载干净：", problem);
            MessageBox.Show("已经卸载。", Name);
            return 0;
        }
        if (Path.GetFileName(Application.ExecutablePath).ToLowerInvariant() == "uninstall.exe")
            return AskToUninstall(Path.GetDirectoryName(Path.GetDirectoryName(Application.ExecutablePath)), quiet, keys);

        string dir = Option(args, "/dir=")
            ?? Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData), "Programs", Name);
        dir = Path.GetFullPath(dir).TrimEnd('\\');
        if (quiet)
        {
            try { Install(dir, (p, t) => { }); return 0; }
            catch (Exception e) { File.WriteAllText(dir + ".error.txt", e.Message); return 1; }
        }
        var failed = WithProgress(progress => Install(dir, progress));
        if (failed != null) return Failed("没有装成功：", failed);
        string exe = Path.Combine(dir, Name + ".exe");
        try
        {
            foreach (string folder in ShortcutFolders()) Shortcut(folder, exe);
            Register(dir);
        }
        catch (Exception e)
        {
            MessageBox.Show("已经装好，但没能放好图标或卸载入口：" + e.Message + "\n程序在：" + exe, Name);
        }
        Process.Start(new ProcessStartInfo(exe) { WorkingDirectory = dir });
        return 0;
    }
}
