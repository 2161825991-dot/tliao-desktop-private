import Cocoa
import WebKit

private let projectPath = "/Users/mhc/Documents/Codex/2026-05-29/agent-open-claw-hermes/agent-hub-local"
private let hubURL = URL(string: "http://127.0.0.1:8765/")!

private func shellQuote(_ value: String) -> String {
    return "'" + value.replacingOccurrences(of: "'", with: "'\\''") + "'"
}

final class AppDelegate: NSObject, NSApplicationDelegate, WKNavigationDelegate {
    private var window: NSWindow!
    private var webView: WKWebView!

    func applicationDidFinishLaunching(_ notification: Notification) {
        startHubIfNeeded()
        buildWindow()

        DispatchQueue.main.asyncAfter(deadline: .now() + 0.8) {
            self.loadHub()
        }
    }

    func applicationShouldTerminateAfterLastWindowClosed(_ sender: NSApplication) -> Bool {
        return false
    }

    func applicationShouldHandleReopen(_ sender: NSApplication, hasVisibleWindows flag: Bool) -> Bool {
        if !flag {
            window.makeKeyAndOrderFront(nil)
            NSApp.activate(ignoringOtherApps: true)
        }
        return true
    }

    private func startHubIfNeeded() {
        let process = Process()
        process.executableURL = URL(fileURLWithPath: "/bin/bash")
        process.arguments = [
            "-lc",
            "cd \(shellQuote(projectPath)) && ./start.sh >> agenthub-native-launcher.log 2>&1"
        ]
        try? process.run()
    }

    private func buildWindow() {
        let frame = NSRect(x: 0, y: 0, width: 1180, height: 820)
        window = NSWindow(
            contentRect: frame,
            styleMask: [.titled, .closable, .miniaturizable, .resizable],
            backing: .buffered,
            defer: false
        )
        window.title = "t聊"
        window.minSize = NSSize(width: 960, height: 640)
        window.center()

        let config = WKWebViewConfiguration()
        config.defaultWebpagePreferences.allowsContentJavaScript = true
        webView = WKWebView(frame: frame, configuration: config)
        webView.navigationDelegate = self
        webView.autoresizingMask = [.width, .height]
        window.contentView = webView

        window.makeKeyAndOrderFront(nil)
        NSApp.activate(ignoringOtherApps: true)
    }

    private func loadHub() {
        webView.load(URLRequest(url: hubURL, cachePolicy: .reloadIgnoringLocalCacheData, timeoutInterval: 8))
    }

    func webView(_ webView: WKWebView, didFail navigation: WKNavigation!, withError error: Error) {
        showRetryPage()
    }

    func webView(_ webView: WKWebView, didFailProvisionalNavigation navigation: WKNavigation!, withError error: Error) {
        showRetryPage()
    }

    private func showRetryPage() {
        let html = """
        <!doctype html>
        <html>
        <head>
          <meta charset="utf-8">
          <style>
            body { margin: 0; display: grid; place-items: center; height: 100vh; font: 14px -apple-system, BlinkMacSystemFont, sans-serif; color: #202733; background: #f5f5f5; }
            main { width: 360px; text-align: center; }
            h1 { font-size: 20px; margin: 0 0 10px; }
            p { color: #69717d; line-height: 1.6; }
            button { height: 36px; padding: 0 18px; border: 0; border-radius: 4px; background: #07c160; color: white; font-weight: 700; }
          </style>
        </head>
        <body>
          <main>
            <h1>t聊正在启动</h1>
            <p>本地服务还没有准备好，请稍等几秒后重试。</p>
            <button onclick="location.href='http://127.0.0.1:8765/'">重新连接</button>
          </main>
        </body>
        </html>
        """
        webView.loadHTMLString(html, baseURL: nil)
    }
}

let app = NSApplication.shared
let delegate = AppDelegate()
app.delegate = delegate
app.setActivationPolicy(.regular)
app.run()
