// A pixel-only primitive. No connection to any desktop, app, or accessibility tree.
// The model supplies a literal label. Only the rectangle of a unique match can
// leave this call. Screen contents and observations stay in the autorelease pool.
import Foundation
import CoreGraphics
import Vision

private func literal(_ text: String) -> String {
    text.precomposedStringWithCanonicalMapping.trimmingCharacters(in: .whitespacesAndNewlines)
}

@_cdecl("live_find_label")
public func findLabel(
    _ pixels: UnsafePointer<UInt8>?, _ width: Int32, _ height: Int32,
    _ label: UnsafePointer<CChar>?, _ output: UnsafeMutablePointer<Int32>?
) -> Int32 {
    guard let pixels, let label, let output, (64...8192).contains(width), (64...8192).contains(height),
          let raw = String(validatingUTF8: label) else { return -1 }
    let w = Int(width), h = Int(height)
    let wanted = literal(raw)
    guard !wanted.isEmpty && wanted.count <= 96 else { return -1 }
    return autoreleasepool {
        guard let provider = CGDataProvider(dataInfo: nil, data: pixels, size: w*h*3, releaseData: { _, _, _ in }),
              let image = CGImage(width: w, height: h, bitsPerComponent: 8, bitsPerPixel: 24, bytesPerRow: w*3,
                                  space: CGColorSpaceCreateDeviceRGB(), bitmapInfo: CGBitmapInfo(rawValue: 0),
                                  provider: provider, decode: nil, shouldInterpolate: false, intent: .defaultIntent)
        else { return -1 }
        let request = VNRecognizeTextRequest()
        request.recognitionLevel = .accurate
        request.usesLanguageCorrection = false
        request.recognitionLanguages = ["en-US", "zh-Hans"]
        request.minimumTextHeight = Float(4.0 / Double(h))
        do {
            try VNImageRequestHandler(cgImage: image, options: [:]).perform([request])
        } catch { return -1 }
        var found: CGRect?
        for observation in request.results ?? [] {
            guard let best = observation.topCandidates(1).first, literal(best.string) == wanted else { continue }
            if found != nil { return 2 }
            guard best.confidence >= 0.5 else { return 0 }
            found = observation.boundingBox
        }
        guard let hit = found else { return 0 }
        let x = Int((hit.midX*Double(w)).rounded(.down))
        let y = Int(((1-hit.midY)*Double(h)).rounded(.down))
        guard x >= 0, y >= 0, x < w, y < h else { return -1 }
        output[0] = Int32(x)
        output[1] = Int32(y)
        output[2] = Int32(ceil(hit.width*Double(w)))
        output[3] = Int32(ceil(hit.height*Double(h)))
        return 1
    }
}
