import Cocoa
import WebKit

let args = CommandLine.arguments
let port = args.count > 1 ? args[1] : "8765"
let base = URL(string: "http://127.0.0.1:\(port)")!

/// 窗口用的是隐藏标题栏（.fullSizeContentView + 透明 titlebar），页面的顶栏就画在
/// 原本标题栏的位置上。WKWebView 会把鼠标事件全部吃掉，所以窗口自己的
/// isMovableByWindowBackground 在这种布局里等于没设——按在页面上一律拖不动。
/// 这里只在顶部这条带子上接管拖动：按下照常交给页面（按钮、选中都正常），
/// 一旦检测到拖动就转成窗口移动，和拖系统标题栏的手感一致。
final class DragWebView: WKWebView {
    static let stripHeight: CGFloat = 40   // 与页面顶栏高度一致（.top 的 min-height）
    private var pressInStrip = false

    private func inStrip(_ e: NSEvent) -> Bool {
        guard let w = window else { return false }
        let fromTop = w.frame.height - e.locationInWindow.y
        return fromTop >= 0 && fromTop <= DragWebView.stripHeight
    }

    override func mouseDown(with event: NSEvent) {
        pressInStrip = inStrip(event)
        super.mouseDown(with: event)
    }

    override func mouseDragged(with event: NSEvent) {
        if pressInStrip, let w = window {
            pressInStrip = false
            w.performDrag(with: event)
            return
        }
        super.mouseDragged(with: event)
    }

    override func mouseUp(with event: NSEvent) {
        pressInStrip = false
        super.mouseUp(with: event)
    }
}

final class AppDelegate: NSObject, NSApplicationDelegate, NSWindowDelegate, WKScriptMessageHandler, WKUIDelegate {
    var window: NSWindow!
    var web: WKWebView!
    var timer: Timer?
    var quitting = false

    func applicationDidFinishLaunching(_ n: Notification) {
        if let bid = Bundle.main.bundleIdentifier {
            let others = NSRunningApplication.runningApplications(withBundleIdentifier: bid)
                .filter { $0 != NSRunningApplication.current }
            if let other = others.first {
                other.activate(options: [.activateAllWindows])
                exit(0)
            }
        }
        NSApp.appearance = NSAppearance(named: .darkAqua)
        buildMenu()

        let cfg = WKWebViewConfiguration()
        cfg.userContentController.add(self, name: "app")
        web = DragWebView(frame: .zero, configuration: cfg)
        web.uiDelegate = self

        window = NSWindow(contentRect: NSRect(x: 0, y: 0, width: 1180, height: 900),
                          styleMask: [.titled, .closable, .miniaturizable, .resizable, .fullSizeContentView],
                          backing: .buffered, defer: false)
        window.title = "门禁卡工具"
        window.minSize = NSSize(width: 980, height: 720)
        window.titlebarAppearsTransparent = true
        window.titleVisibility = .hidden
        window.standardWindowButton(.closeButton)?.isHidden = true
        window.standardWindowButton(.miniaturizeButton)?.isHidden = true
        window.standardWindowButton(.zoomButton)?.isHidden = true
        window.backgroundColor = NSColor(srgbRed: 0.043, green: 0.055, blue: 0.078, alpha: 1)
        window.center()
        // 标题栏是隐藏的，不设这一项窗口就完全拖不动；设了之后按住窗口内任意空白处即可拖动
        window.isMovableByWindowBackground = true
        window.contentView = web
        window.delegate = self
        window.makeKeyAndOrderFront(nil)
        NSApp.activate(ignoringOtherApps: true)
        web.load(URLRequest(url: base))

        // 窗口失去焦点时，把三个圆点刷成灰色（macOS 标准行为：非活动窗口的交通灯不带颜色）
        for (name, active) in [(NSWindow.didBecomeKeyNotification, true),
                               (NSWindow.didResignKeyNotification, false)] {
            NotificationCenter.default.addObserver(forName: name, object: window, queue: .main) { [weak self] _ in
                self?.web.evaluateJavaScript("document.body.classList.toggle('inactive', \(!active))")
            }
        }

        timer = Timer.scheduledTimer(withTimeInterval: 2.0, repeats: true) { [weak self] _ in
            self?.checkServer()
        }
        if let p = Bundle.main.path(forResource: "AppIcon", ofType: "icns"),
           let img = NSImage(contentsOfFile: p) {
            NSApp.applicationIconImage = img
        }
    }

    func buildMenu() {
        let main = NSMenu()

        let appItem = NSMenuItem()
        main.addItem(appItem)
        let appMenu = NSMenu()
        appMenu.addItem(withTitle: "关于门禁卡工具",
                        action: #selector(NSApplication.orderFrontStandardAboutPanel(_:)),
                        keyEquivalent: "")
        appMenu.addItem(.separator())
        appMenu.addItem(withTitle: "隐藏门禁卡工具", action: #selector(NSApplication.hide(_:)), keyEquivalent: "h")
        let hideOthers = appMenu.addItem(withTitle: "隐藏其他",
                                         action: #selector(NSApplication.hideOtherApplications(_:)),
                                         keyEquivalent: "h")
        hideOthers.keyEquivalentModifierMask = [.command, .option]
        appMenu.addItem(.separator())
        appMenu.addItem(withTitle: "退出门禁卡工具", action: #selector(NSApplication.terminate(_:)), keyEquivalent: "q")
        appItem.submenu = appMenu

        let editItem = NSMenuItem()
        main.addItem(editItem)
        let editMenu = NSMenu(title: "编辑")
        editMenu.addItem(withTitle: "撤销", action: Selector(("undo:")), keyEquivalent: "z")
        editMenu.addItem(withTitle: "重做", action: Selector(("redo:")), keyEquivalent: "Z")
        editMenu.addItem(.separator())
        editMenu.addItem(withTitle: "剪切", action: #selector(NSText.cut(_:)), keyEquivalent: "x")
        editMenu.addItem(withTitle: "拷贝", action: #selector(NSText.copy(_:)), keyEquivalent: "c")
        editMenu.addItem(withTitle: "粘贴", action: #selector(NSText.paste(_:)), keyEquivalent: "v")
        editMenu.addItem(withTitle: "全选", action: #selector(NSText.selectAll(_:)), keyEquivalent: "a")
        editItem.submenu = editMenu

        let winItem = NSMenuItem()
        main.addItem(winItem)
        let winMenu = NSMenu(title: "窗口")
        winMenu.addItem(withTitle: "最小化", action: #selector(NSWindow.miniaturize(_:)), keyEquivalent: "m")
        winMenu.addItem(withTitle: "缩放", action: #selector(NSWindow.zoom(_:)), keyEquivalent: "")
        winMenu.addItem(withTitle: "关闭窗口", action: #selector(NSWindow.performClose(_:)), keyEquivalent: "w")
        winItem.submenu = winMenu

        let viewItem = NSMenuItem()
        main.addItem(viewItem)
        let viewMenu = NSMenu(title: "显示")
        viewMenu.addItem(withTitle: "重新载入", action: #selector(reload(_:)), keyEquivalent: "r")
        viewItem.submenu = viewMenu

        NSApp.mainMenu = main
    }

    // WKWebView 默认不实现 JS 的 alert/confirm：alert 不显示、confirm 直接返回 false。
    // 不补这三个方法，页面里 doWrite() 的 confirm() 永远拿到 false，写卡按钮看起来就"点了没反应"。
    func webView(_ webView: WKWebView, runJavaScriptAlertPanelWithMessage message: String,
                 initiatedByFrame frame: WKFrameInfo, completionHandler: @escaping () -> Void) {
        let a = NSAlert()
        a.messageText = message
        a.addButton(withTitle: "好")
        a.runModal()
        completionHandler()
    }

    func webView(_ webView: WKWebView, runJavaScriptConfirmPanelWithMessage message: String,
                 initiatedByFrame frame: WKFrameInfo, completionHandler: @escaping (Bool) -> Void) {
        let a = NSAlert()
        a.messageText = message
        a.addButton(withTitle: "确定")
        a.addButton(withTitle: "取消")
        completionHandler(a.runModal() == .alertFirstButtonReturn)
    }

    func webView(_ webView: WKWebView, runJavaScriptTextInputPanelWithPrompt prompt: String,
                 defaultText: String?, initiatedByFrame frame: WKFrameInfo,
                 completionHandler: @escaping (String?) -> Void) {
        completionHandler(defaultText)
    }

    @objc func reload(_ sender: Any?) { web.reload() }

    func userContentController(_ userContentController: WKUserContentController,
                               didReceive message: WKScriptMessage) {
        switch message.body as? String {
        case "minimize": window.miniaturize(nil)
        case "zoom": window.zoom(nil)
        case "close": window.performClose(nil)
        default: break
        }
    }

    func checkServer() {
        var req = URLRequest(url: base.appendingPathComponent("api/ping"))
        req.timeoutInterval = 1.5
        URLSession.shared.dataTask(with: req) { [weak self] _, resp, err in
            let code = (resp as? HTTPURLResponse)?.statusCode ?? 0
            if err != nil || code != 200 {
                DispatchQueue.main.async { self?.shutdown() }
            }
        }.resume()
    }

    func windowWillClose(_ notification: Notification) { shutdown() }

    func applicationWillTerminate(_ notification: Notification) { postQuit() }

    func postQuit() {
        var req = URLRequest(url: base.appendingPathComponent("api/quit"))
        req.httpMethod = "POST"
        req.timeoutInterval = 1
        URLSession.shared.dataTask(with: req).resume()
    }

    func shutdown() {
        if quitting { return }
        quitting = true
        postQuit()
        DispatchQueue.main.asyncAfter(deadline: .now() + 0.35) { NSApp.terminate(nil) }
    }
}

let app = NSApplication.shared
let delegate = AppDelegate()
app.delegate = delegate
app.setActivationPolicy(.regular)
app.run()
