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
//   devclick pos                 -> print current cursor "x,y"
//   devclick move  <x> <y>       -> warp cursor (no click) — for calibration
//   devclick click <x> <y>       -> left click at global point (x,y)
import CoreGraphics
import Foundation

func die() -> Never {
    FileHandle.standardError.write("usage: devclick pos|move|click [x y]\n".data(using: .utf8)!)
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
case "click":
    guard a.count >= 4, let x = Double(a[2]), let y = Double(a[3]) else { die() }
    let p = CGPoint(x: x, y: y)
    CGWarpMouseCursorPosition(p)
    usleep(40_000)
    CGEvent(mouseEventSource: src, mouseType: .leftMouseDown, mouseCursorPosition: p, mouseButton: .left)?.post(tap: .cghidEventTap)
    usleep(60_000)
    CGEvent(mouseEventSource: src, mouseType: .leftMouseUp, mouseCursorPosition: p, mouseButton: .left)?.post(tap: .cghidEventTap)
default:
    die()
}
