import CoreGraphics
import CoreVideo
import Accelerate

/// In single-window captures a sheet can have its own screenRect while the
/// backing surface contains the *parent and sheet*, plus unused pixels.
/// Recover the interactive region using measured content extent and scale.
struct WindowProjection {
    static func crop(active: CGRect, visible: [CGRect], content: CGRect,
                     contentScale: CGFloat, displayScale: CGFloat, pixels: CGSize, preceding: CGRect? = nil) -> CGRect? {
        guard contentScale.isFinite, contentScale > 0, displayScale.isFinite, displayScale > 0,
              !content.isEmpty, !active.isEmpty, pixels.width > 0, pixels.height > 0 else { return nil }
        let size = CGSize(width: content.width / contentScale, height: content.height / contentScale)
        func matches(_ r: CGRect) -> Bool {
            abs(r.width - size.width) <= 2 && abs(r.height - size.height) <= 2
        }
        let source: CGRect
        if matches(active) { source = active }
        else {
            let candidates = visible.filter { matches($0) && $0.insetBy(dx: -1, dy: -1).contains(active) }
            guard let first = candidates.first,
                  first == preceding || candidates.allSatisfy({ $0 == first }) else { return nil }
            source = first
        }
        let surface = CGRect(origin: .zero, size: pixels)
        let rect = CGRect(x: content.minX + (active.minX - source.minX) * contentScale,
                          y: content.minY + (active.minY - source.minY) * contentScale,
                          width: active.width * contentScale, height: active.height * contentScale)
        let measured = rect.applying(CGAffineTransform(scaleX: displayScale, y: displayScale))
        guard surface.insetBy(dx: -3, dy: -3).contains(measured) else { return nil }
        // Floating point noise can make ceil(720) produce a spurious row.
        let rounded = CGRect(x: measured.minX.rounded(), y: measured.minY.rounded(),
                             width: measured.width.rounded(), height: measured.height.rounded())
        let clipped = rounded.intersection(surface)
        return clipped.width > 1 && clipped.height > 1 ? clipped : nil
    }

    /// Map the active pixels back to the existing Live video dimensions.
    /// Both buffers stay in memory. No intermediate image is persisted.
    static func project(_ buffer: CVPixelBuffer, crop: CGRect) -> CVPixelBuffer? {
        let width = CVPixelBufferGetWidth(buffer), height = CVPixelBufferGetHeight(buffer)
        let bounds = CGRect(x: 0, y: 0, width: width, height: height)
        guard bounds.contains(crop), !crop.isEmpty, crop == crop.integral,
              CVPixelBufferGetPixelFormatType(buffer) == kCVPixelFormatType_32BGRA else { return nil }
        if bounds == crop { return buffer }
        var result: CVPixelBuffer?
        guard CVPixelBufferCreate(nil, width, height, kCVPixelFormatType_32BGRA,
                                  [kCVPixelBufferIOSurfacePropertiesKey: [:]] as CFDictionary, &result) == kCVReturnSuccess,
              let result, CVPixelBufferLockBaseAddress(buffer, .readOnly) == kCVReturnSuccess else { return nil }
        defer { CVPixelBufferUnlockBaseAddress(buffer, .readOnly) }
        guard CVPixelBufferLockBaseAddress(result, []) == kCVReturnSuccess else { return nil }
        defer { CVPixelBufferUnlockBaseAddress(result, []) }
        guard let base = CVPixelBufferGetBaseAddress(buffer), let dest = CVPixelBufferGetBaseAddress(result) else { return nil }
        let stride = CVPixelBufferGetBytesPerRow(buffer)
        var src = vImage_Buffer(data: base.advanced(by: Int(crop.minY) * stride + 4 * Int(crop.minX)),
                                height: UInt(crop.height), width: UInt(crop.width), rowBytes: stride)
        var dst = vImage_Buffer(data: dest, height: UInt(height), width: UInt(width),
                                rowBytes: CVPixelBufferGetBytesPerRow(result))
        guard vImageScale_ARGB8888(&src, &dst, nil, vImage_Flags(kvImageNoFlags)) == kvImageNoError else { return nil }
        return result
    }
}
