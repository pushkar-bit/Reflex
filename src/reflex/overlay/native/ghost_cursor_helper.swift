import AppKit
import Foundation

struct OverlayCommand: Decodable {
    let command: String
    let x: Double?
    let y: Double?
    let width: Double?
    let height: Double?
    let label: String?
    let state: String?
}

final class GhostCursorView: NSView {
    var cursorPoint: NSPoint = .zero
    var highlightRect: NSRect = .zero
    var labelText: String = ""
    var visualState: String = "hidden"

    override func draw(_ dirtyRect: NSRect) {
        super.draw(dirtyRect)
        NSColor.clear.setFill()
        dirtyRect.fill()
        if visualState == "hidden" {
            return
        }

        let accent: NSColor
        switch visualState {
        case "proposed": accent = NSColor(calibratedRed: 0.39, green: 0.40, blue: 0.95, alpha: 0.90)
        case "validating": accent = NSColor(calibratedRed: 0.08, green: 0.72, blue: 0.65, alpha: 0.90)
        case "awaiting_approval": accent = NSColor(calibratedRed: 0.96, green: 0.62, blue: 0.04, alpha: 0.95)
        case "executing": accent = NSColor(calibratedRed: 0.13, green: 0.77, blue: 0.37, alpha: 0.95)
        case "paused": accent = NSColor(calibratedRed: 0.85, green: 0.47, blue: 0.02, alpha: 0.90)
        default: accent = NSColor(calibratedRed: 0.58, green: 0.64, blue: 0.72, alpha: 0.85)
        }

        if highlightRect.width > 0 && highlightRect.height > 0 {
            let boxPath = NSBezierPath(roundedRect: highlightRect, xRadius: 8, yRadius: 8)
            accent.withAlphaComponent(0.14).setFill()
            boxPath.fill()
            accent.setStroke()
            boxPath.lineWidth = 2.0
            let pattern: [CGFloat] = [5, 3]
            boxPath.setLineDash(pattern, count: 2, phase: 0)
            boxPath.stroke()
        }

        // Translucent ghost pointer polygon separate from OS cursor
        let ptr = NSBezierPath()
        ptr.move(to: cursorPoint)
        ptr.line(to: NSPoint(x: cursorPoint.x + 3, y: cursorPoint.y - 24))
        ptr.line(to: NSPoint(x: cursorPoint.x + 9, y: cursorPoint.y - 16))
        ptr.line(to: NSPoint(x: cursorPoint.x + 19, y: cursorPoint.y - 17))
        ptr.close()
        accent.setFill()
        ptr.fill()
        NSColor.white.withAlphaComponent(0.95).setStroke()
        ptr.lineWidth = 1.4
        ptr.stroke()

        if !labelText.isEmpty {
            let attrs: [NSAttributedString.Key: Any] = [
                .font: NSFont.systemFont(ofSize: 12, weight: .medium),
                .foregroundColor: NSColor.white,
            ]
            let size = (labelText as NSString).size(withAttributes: attrs)
            let pillRect = NSRect(
                x: cursorPoint.x + 16,
                y: max(8, cursorPoint.y - 44),
                width: size.width + 18,
                height: size.height + 10
            )
            let pill = NSBezierPath(roundedRect: pillRect, xRadius: pillRect.height / 2, yRadius: pillRect.height / 2)
            accent.withAlphaComponent(0.92).setFill()
            pill.fill()
            (labelText as NSString).draw(
                at: NSPoint(x: pillRect.origin.x + 9, y: pillRect.origin.y + 5),
                withAttributes: attrs
            )
        }
    }
}

final class OverlayAppDelegate: NSObject, NSApplicationDelegate {
    private var window: NSWindow!
    private var overlayView: GhostCursorView!

    func applicationDidFinishLaunching(_ notification: Notification) {
        let frame = NSScreen.main?.frame ?? NSRect(x: 0, y: 0, width: 1440, height: 900)
        window = NSWindow(
            contentRect: frame,
            styleMask: .borderless,
            backing: .buffered,
            defer: false
        )
        window.backgroundColor = .clear
        window.isOpaque = false
        window.hasShadow = false
        window.level = .screenSaver
        window.collectionBehavior = [.canJoinAllSpaces, .fullScreenAuxiliary, .ignoresCycle]
        // Non-intercepting click-through + excluded from screen capture where OS permits.
        window.ignoresMouseEvents = true
        window.sharingType = .none

        overlayView = GhostCursorView(frame: frame)
        window.contentView = overlayView
        window.orderFrontRegardless()

        DispatchQueue.global(qos: .userInteractive).async { [weak self] in
            let decoder = JSONDecoder()
            while let line = readLine() {
                guard let data = line.data(using: .utf8),
                      let cmd = try? decoder.decode(OverlayCommand.self, from: data) else {
                    continue
                }
                DispatchQueue.main.async {
                    self?.apply(command: cmd, screenHeight: frame.height)
                }
                if cmd.command == "quit" {
                    DispatchQueue.main.async {
                        NSApp.terminate(nil)
                    }
                    break
                }
            }
        }
    }

    private func apply(command: OverlayCommand, screenHeight: CGFloat) {
        switch command.command {
        case "hide":
            overlayView.visualState = "hidden"
        case "update":
            overlayView.visualState = command.state ?? "proposed"
            let x = CGFloat(command.x ?? 0)
            let yTop = CGFloat(command.y ?? 0)
            let flippedY = screenHeight - yTop
            overlayView.cursorPoint = NSPoint(x: x, y: flippedY)
            if let w = command.width, let h = command.height, w > 0, h > 0 {
                overlayView.highlightRect = NSRect(
                    x: x - CGFloat(w) / 2.0,
                    y: flippedY - CGFloat(h) / 2.0,
                    width: CGFloat(w),
                    height: CGFloat(h)
                )
            } else {
                overlayView.highlightRect = .zero
            }
            overlayView.labelText = command.label ?? ""
        default:
            break
        }
        overlayView.needsDisplay = true
    }
}

let app = NSApplication.shared
app.setActivationPolicy(.accessory)
let delegate = OverlayAppDelegate()
app.delegate = delegate
app.run()
