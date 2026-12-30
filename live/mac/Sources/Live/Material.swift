#if compiler(<6.2)
import SwiftUI

// The older SDK has system materials but no Liquid Glass.
struct GlassEffectContainer<Content: View>: View {
    let spacing: CGFloat
    @ViewBuilder let content: () -> Content
    var body: some View { content() }
}

struct PanelMaterial {
    let color: Color
    static let regular = PanelMaterial(color: .clear)
    func tint(_ color: Color) -> Self { .init(color: color) }
}

extension View {
    func glassEffect<S: Shape>(_ style: PanelMaterial, in shape: S) -> some View {
        background(style.color, in: shape).background(.regularMaterial, in: shape)
    }
}
#endif
