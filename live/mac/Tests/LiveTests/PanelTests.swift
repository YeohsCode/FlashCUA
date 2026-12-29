import CoreGraphics
import XCTest
@testable import Live

final class PanelTests: XCTestCase {
    func testBoundWindowExcludesHiddenHelpersAndOtherApps() {
        let doc = CGRect(x: 0, y: 0, width: 1280, height: 720)
        let helper = CGRect(x: 0, y: 0, width: 2560, height: 1440)
        let dialog = CGRect(x: 100, y: 90, width: 430, height: 220)
        let windows: [(CGWindowID, pid_t?, Bool, CGRect)] = [
            (1, 42, false, helper), (2, 77, true, helper), (3, 42, true, doc), (4, 42, true, dialog)
        ]
        XCTAssertEqual(Eyes.windowID(for: 42, ordered: [2, 1, 3], candidates: windows), 3)
        XCTAssertEqual(Eyes.windowID(for: 42, ordered: [2, 4, 3], candidates: windows), 4)
        XCTAssertNil(Eyes.windowID(for: 42, ordered: [2, 1], candidates: windows))
        XCTAssertNil(Eyes.windowID(for: 42, ordered: [], candidates: windows))
    }

    // Keep send and pause in a single actor turn. No screen, network or
    // microphone operation is allowed to start during these checks.
    func testEscapeThenReturnWhilePaused() async {
        await MainActor.run {
            let model = Model()
            model.stop()
            XCTAssertEqual(model.state, .off)
            model.typed = "  Show me the file\n"
            model.send()
            XCTAssertEqual(model.pending, "Show me the file")
            XCTAssertEqual(model.typed, "")
            XCTAssertEqual(model.words, model.pending)
            XCTAssertEqual(model.state, .connecting)
            XCTAssertFalse(model.mic)
            XCTAssertFalse(model.listening)
            model.toggle()
            XCTAssertNil(model.pending)
            XCTAssertEqual(model.state, .off)
        }
    }

    func testEscapeCancelsPendingRequest() async {
        await MainActor.run {
            let model = Model()
            model.typed = "Open my file"
            model.send()
            model.stop()
            XCTAssertNil(model.pending)
            XCTAssertEqual(model.state, .connecting)
            model.typed = "Search instead"
            model.send()
            XCTAssertEqual(model.pending, "Search instead")
            model.toggle()
            model.stop()
            XCTAssertEqual(model.state, .off)
        }
    }

    func testEmptyInputStaysPaused() async {
        await MainActor.run {
            let model = Model()
            model.typed = " \t\n"
            model.send()
            XCTAssertNil(model.pending)
            XCTAssertEqual(model.state, .off)
            XCTAssertFalse(model.listening)
        }
    }

    func testVoiceRequiresServerOrLocalRecognition() async {
        await MainActor.run {
            XCTAssertFalse(Model.allowsVoice(local: false, endpoint: ["asr": "0"]))
            XCTAssertTrue(Model.allowsVoice(local: true, endpoint: ["asr": "0"]))
            XCTAssertTrue(Model.allowsVoice(local: false, endpoint: ["asr": "1"]))
            XCTAssertTrue(Model.allowsVoice(local: false, endpoint: [:])) // old servers
        }
    }
}
