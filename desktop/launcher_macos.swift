import AppKit

let resources = Bundle.main.resourceURL!
let data = ProcessInfo.processInfo.environment["SHORT_VIDEO_DATA"].map { URL(fileURLWithPath: $0) }
    ?? FileManager.default.homeDirectoryForCurrentUser.appendingPathComponent("短视频工作台")

func service(input: FileHandle, headless: Bool) -> Process {
    let task = Process()
    task.executableURL = resources.appendingPathComponent("runtime/bin/python3.11")
    task.arguments = ["-I", "-B", "-X", "utf8", resources.appendingPathComponent("app/desktop/main.py").path,
                      "--mac-launcher"] + (headless ? ["--no-window"] : [])
    task.currentDirectoryURL = resources
    task.standardInput = input
    return task
}

// The installation check uses the same resource lookup, interpreter and shutdown protocol.
if CommandLine.arguments.contains("--no-window") {
    let child = service(input: FileHandle.standardInput, headless: true)
    try child.run()
    child.waitUntilExit()
    exit(child.terminationStatus)
}

final class Studio: NSObject, NSApplicationDelegate {
    let commands = Pipe()
    var item: NSStatusItem!
    var stopping = false
    lazy var child = service(input: commands.fileHandleForReading, headless: false)

    func applicationDidFinishLaunching(_ notification: Notification) {
        item = NSStatusBar.system.statusItem(withLength: NSStatusItem.variableLength)
        item.button?.title = "短视频"
        let menu = NSMenu()
        for (label, action) in [("打开工作台", #selector(showStudio)), ("打开作品目录", #selector(showData)),
                                ("退出工作台", #selector(quit))] {
            menu.addItem(withTitle: label, action: action, keyEquivalent: "").target = self
        }
        item.menu = menu
        child.terminationHandler = { process in
            DispatchQueue.main.async {
                if process.terminationStatus != 0 { self.error() }
                NSApp.terminate(nil)
            }
        }
        do {
            try child.run()
            commands.fileHandleForReading.closeFile()
        } catch {
            self.error()
            NSApp.terminate(nil)
        }
    }

    func error() {
        let alert = NSAlert()
        alert.messageText = "短视频工作台无法运行"
        alert.informativeText = "请检查钥匙串访问权限和日志：\(data.appendingPathComponent("app.log").path)"
        alert.runModal()
    }

    func applicationShouldHandleReopen(_ sender: NSApplication, hasVisibleWindows flag: Bool) -> Bool {
        showStudio()
        return true
    }

    @objc func showStudio() {
        if !stopping && child.isRunning {
            try? commands.fileHandleForWriting.write(contentsOf: Data("open\n".utf8))
        }
    }

    @objc func showData() {
        NSWorkspace.shared.open(data)
    }

    @objc func quit() {
        guard !stopping else { return }
        stopping = true
        item.button?.title = "等待任务结束"
        // EOF requests a graceful shutdown; never kill a paid job.
        commands.fileHandleForWriting.closeFile()
    }
}

signal(SIGPIPE, SIG_IGN)
let studio = Studio()
let app = NSApplication.shared
app.setActivationPolicy(.accessory)
app.delegate = studio
app.run()
