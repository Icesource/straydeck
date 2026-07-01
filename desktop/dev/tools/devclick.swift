// devclick — DEV-ONLY test helper for the stray Mac desktop shell (DD-044).
//
// Synthesizes mouse input via CGEvent so the dev/test loop can drive and verify
// the menu-bar popover (e.g. "click outside → dismiss") on this machine without a
// human clicking each time. This is ordinary UI-automation, the same capability
// as macOS `cliclick` or computer-use agents.
//
// It is intentionally TRANSPARENT and NOT obfuscated: source lives in the repo,
// the built binary is ad-hoc code-signed (stable cdhash), and it does exactly one
// thing — post a mouse move/click at given global coordinates. It is NOT for
// production and makes NO attempt to hide from or defeat any security software.
// If corporate EDR flags it, allowlist it by its code signature (cdhash).
//
//   devclick pos                       -> print current cursor "x,y"
//   devclick move  <x> <y>             -> warp cursor (no click) — for calibration
//   devclick click <x> <y>             -> left click at global point (x,y)
//   devclick shiftdrag <x1> <y1> <x2> <y2>
//                                      -> Shift+drag select (the stray terminal's
//                                         copy gesture: bypasses tmux mouse mode)
import CoreGraphics
import Foundation

func die() -> Never {
    FileHandle.standardError.write("usage: devclick pos|move|click|shiftdrag [coords]\n".data(using: .utf8)!)
    exit(2)
}
let a = CommandLine.arguments
guard a.count >= 2 else { die() }
let src = CGEventSource(stateID: .hidSystemState)
switch a[1] {
case "pos":
    let p = CGEvent(source: nil)?.location ?? .zero
    print("\(p.x),\(p.y)")
case "move":
    guard a.count >= 4, let x = Double(a[2]), let y = Double(a[3]) else { die() }
    CGWarpMouseCursorPosition(CGPoint(x: x, y: y))
case "hover":
    // post real mouseMoved events (not just warp) so tracking areas / CSS :hover fire
    guard a.count >= 4, let x = Double(a[2]), let y = Double(a[3]) else { die() }
    let p = CGPoint(x: x, y: y)
    for _ in 0..<4 {
        CGEvent(mouseEventSource: src, mouseType: .mouseMoved, mouseCursorPosition: p, mouseButton: .left)?.post(tap: .cghidEventTap)
        usleep(30_000)
    }
case "click":
    guard a.count >= 4, let x = Double(a[2]), let y = Double(a[3]) else { die() }
    let p = CGPoint(x: x, y: y)
    CGWarpMouseCursorPosition(p)
    usleep(40_000)
    CGEvent(mouseEventSource: src, mouseType: .leftMouseDown, mouseCursorPosition: p, mouseButton: .left)?.post(tap: .cghidEventTap)
    usleep(60_000)
    CGEvent(mouseEventSource: src, mouseType: .leftMouseUp, mouseCursorPosition: p, mouseButton: .left)?.post(tap: .cghidEventTap)
case "key":
    // raw HID keyDown/Up → routes to the system KEY window (whatever has keyboard
    // focus), unlike osascript keystroke which targets the frontmost app.
    guard a.count >= 3, let kc = UInt16(a[2]) else { die() }
    CGEvent(keyboardEventSource: src, virtualKey: kc, keyDown: true)?.post(tap: .cghidEventTap)
    usleep(30_000)
    CGEvent(keyboardEventSource: src, virtualKey: kc, keyDown: false)?.post(tap: .cghidEventTap)
case "windows":
    // 列出窗口(id / owner / bounds / title)—— 配合 `screencapture -o -l<id>` 可【只截某个窗】,
    // 不截整屏、不碰光标、不需要窗在当前空间可见 → 非侵入式测试。可选 arg 过滤 owner 子串。
    let filter = a.count >= 3 ? a[2].lowercased() : ""
    let opts = CGWindowListOption(rawValue: 0) // all windows incl. off-screen / other spaces
    guard let list = CGWindowListCopyWindowInfo(opts, kCGNullWindowID) as? [[String: Any]] else { exit(1) }
    for w in list {
        let owner = (w[kCGWindowOwnerName as String] as? String) ?? ""
        if !filter.isEmpty && !owner.lowercased().contains(filter) { continue }
        let id = (w[kCGWindowNumber as String] as? Int) ?? 0
        let title = (w[kCGWindowName as String] as? String) ?? ""
        let b = (w[kCGWindowBounds as String] as? [String: Any]) ?? [:]
        let x = (b["X"] as? Double) ?? 0, y = (b["Y"] as? Double) ?? 0
        let ww = (b["Width"] as? Double) ?? 0, hh = (b["Height"] as? Double) ?? 0
        print("\(id)\t\(owner)\t\(Int(x)),\(Int(y)),\(Int(ww))x\(Int(hh))\t\(title)")
    }
case "drag":
    // plain left-drag (no modifier) — to test window dragging (title-bar drag region)
    guard a.count >= 6, let x1 = Double(a[2]), let y1 = Double(a[3]),
          let x2 = Double(a[4]), let y2 = Double(a[5]) else { die() }
    let q1 = CGPoint(x: x1, y: y1), q2 = CGPoint(x: x2, y: y2)
    func dev(_ t: CGEventType, _ p: CGPoint) -> CGEvent? {
        CGEvent(mouseEventSource: src, mouseType: t, mouseCursorPosition: p, mouseButton: .left)
    }
    CGWarpMouseCursorPosition(q1); usleep(60_000)
    dev(.leftMouseDown, q1)?.post(tap: .cghidEventTap); usleep(80_000)
    for i in 1...16 {
        let f = Double(i) / 16.0
        let pi = CGPoint(x: x1 + (x2 - x1) * f, y: y1 + (y2 - y1) * f)
        dev(.leftMouseDragged, pi)?.post(tap: .cghidEventTap); usleep(22_000)
    }
    dev(.leftMouseUp, q2)?.post(tap: .cghidEventTap)
case "shiftdrag":
    guard a.count >= 6, let x1 = Double(a[2]), let y1 = Double(a[3]),
          let x2 = Double(a[4]), let y2 = Double(a[5]) else { die() }
    let p1 = CGPoint(x: x1, y: y1), p2 = CGPoint(x: x2, y: y2)
    func ev(_ t: CGEventType, _ p: CGPoint) -> CGEvent? {
        let e = CGEvent(mouseEventSource: src, mouseType: t, mouseCursorPosition: p, mouseButton: .left)
        e?.flags = .maskShift
        return e
    }
    CGWarpMouseCursorPosition(p1); usleep(40_000)
    ev(.leftMouseDown, p1)?.post(tap: .cghidEventTap); usleep(30_000)
    // a few intermediate drag points so the selection registers
    for i in 1...6 {
        let f = Double(i) / 6.0
        let pi = CGPoint(x: x1 + (x2 - x1) * f, y: y1 + (y2 - y1) * f)
        ev(.leftMouseDragged, pi)?.post(tap: .cghidEventTap); usleep(15_000)
    }
    ev(.leftMouseUp, p2)?.post(tap: .cghidEventTap)
default:
    die()
}
