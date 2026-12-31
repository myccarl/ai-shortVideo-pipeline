// The file people double-click. Starts the bundled Python without a console window.
// Python gets a hidden console, so the FFmpeg processes it starts do not flash one either.
using System;
using System.Diagnostics;
using System.Drawing;
using System.IO;
using System.Windows.Forms;

static class Launcher
{
    [STAThread]
    static int Main(string[] args)
    {
        string root = AppDomain.CurrentDomain.BaseDirectory;
        string python = Path.Combine(root, "runtime", "python.exe");
        string script = Path.Combine(root, "app", "desktop", "main.py");
        try
        {
            if (!File.Exists(python) || !File.Exists(script))
                return Fail("程序文件不完整。请把整个文件夹一起解压，不要只拿出这一个文件。");
            var info = new ProcessStartInfo(python, "-I -X utf8 \"" + script + "\" " + string.Join(" ", args));
            info.UseShellExecute = false;
            info.CreateNoWindow = true;
            info.RedirectStandardOutput = true;
            info.WorkingDirectory = root;
            using (var process = Process.Start(info))
            {
                ShowUntilReady(process);
                process.WaitForExit(int.MaxValue);
                if (process.ExitCode == 0) return 0;
            }
            return Fail("没能打开。原因记在用户文件夹里的「短视频工作台\\app.log」。");
        }
        catch (Exception e)
        {
            return Fail("没能打开：" + e.Message);
        }
    }

    // The first start can take half a minute on a busy computer; say so instead of showing nothing.
    static void ShowUntilReady(Process process)
    {
        bool ready = false;
        process.OutputDataReceived += (s, e) => { if (e.Data == "ready") ready = true; };
        process.BeginOutputReadLine();
        var note = new Form
        {
            Text = "短视频工作台", ClientSize = new Size(360, 120), FormBorderStyle = FormBorderStyle.FixedDialog,
            StartPosition = FormStartPosition.CenterScreen, ControlBox = false, BackColor = Color.White
        };
        note.Controls.Add(new Label
        {
            Text = "正在打开，请稍等…", Dock = DockStyle.Fill, TextAlign = ContentAlignment.MiddleCenter,
            Font = new Font("Microsoft YaHei UI", 14f)
        });
        var timer = new Timer { Interval = 200 };
        timer.Tick += (s, e) => { if (ready || process.HasExited) note.Close(); };
        timer.Start();
        Application.EnableVisualStyles();
        Application.Run(note);
        timer.Dispose();
    }

    static int Fail(string text)
    {
        MessageBox.Show(text, "短视频工作台", MessageBoxButtons.OK, MessageBoxIcon.Error);
        return 1;
    }
}
