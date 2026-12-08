// HeyListen.app's launcher: starts `python -m heylisten` from the virtual environment and stays
// alive while it runs.
//
// Why a launcher instead of running Python directly: macOS asks for microphone and
// system-audio permission on behalf of the app that started the process ("HeyListen", with
// the reasons in Info.plist), and Python inherits that permission as a child of this app.
//
// Opening the app again (Dock, Spotlight, Finder) runs `python -m heylisten` once more, which
// hands "show the home window" to the running copy and exits.

import AppKit

let info = Bundle.main.infoDictionary ?? [:]
let python = info["HLPython"] as? String ?? ""
let root = info["HLProjectRoot"] as? String ?? ""

func spawn(_ args: [String]) -> Process? {
    let p = Process()
    p.executableURL = URL(fileURLWithPath: python)
    p.arguments = ["-m", "heylisten"] + args
    p.currentDirectoryURL = URL(fileURLWithPath: root)
    var env = ProcessInfo.processInfo.environment
    env["HEYLISTEN_APP"] = Bundle.main.bundlePath
    env["HEYLISTEN_SYSCAP"] = Bundle.main.bundleURL.appendingPathComponent("Contents/MacOS/heylisten-syscap").path
    env["PYTHONUNBUFFERED"] = "1"
    p.environment = env
    do {
        try p.run()
        return p
    } catch {
        return nil
    }
}

final class Launcher: NSObject, NSApplicationDelegate {
    var main: Process?

    func applicationDidFinishLaunching(_ note: Notification) {
        guard FileManager.default.isExecutableFile(atPath: python) else {
            let alert = NSAlert()
            alert.messageText = "HeyListen's Python environment is missing"
            alert.informativeText = "Expected \(python).\n\nRun mac/setup.sh in the HeyListen folder (\(root)) again."
            alert.runModal()
            NSApp.terminate(nil)
            return
        }
        // Options from `open -a HeyListen --args --background` (the login item) or none.
        let args = CommandLine.arguments.dropFirst().filter { !$0.hasPrefix("-psn_") }
        main = spawn(Array(args))
        guard let main else { NSApp.terminate(nil); return }
        main.terminationHandler = { _ in DispatchQueue.main.async { NSApp.terminate(nil) } }
    }

    func applicationShouldHandleReopen(_ sender: NSApplication, hasVisibleWindows flag: Bool) -> Bool {
        _ = spawn([])   // a second launch: the running copy shows its home window
        return false
    }

    func applicationWillTerminate(_ note: Notification) {
        if let main, main.isRunning {
            main.terminate()
            main.waitUntilExit()
        }
    }
}

let app = NSApplication.shared
let delegate = Launcher()
app.delegate = delegate
app.setActivationPolicy(.prohibited)   // the Python app shows the Dock icon and menu bar item
app.run()
