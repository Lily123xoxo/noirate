import XCTest

@testable import AudioIO

final class LeftOutTests: XCTestCase {
    private let running = [
        AudioProcess(id: 146, bundleID: "com.hnc.Discord.helper", pid: 4),
        AudioProcess(id: 140, bundleID: "com.example.Music", pid: 1),
        AudioProcess(id: 143, bundleID: "com.hnc.Discord.helper.Renderer", pid: 2),
        AudioProcess(id: 145, bundleID: "com.hnc.Discord", pid: 3),
        AudioProcess(id: 150, bundleID: "com.hnc.DiscordPTB.helper.Renderer", pid: 5),
    ]

    func testAPrefixCoversAnAppItsOtherBuildsAndItsHelpers() {
        let covered = LeftOut.covered(running, by: ["com.hnc.Discord"])
        XCTAssertEqual(covered.map(\.id), [143, 145, 146, 150])
    }

    func testOtherProgramsStayInTheFeed() {
        XCTAssertEqual(LeftOut.covered(running, by: ["com.example.Call"]), [])
        XCTAssertEqual(LeftOut.covered(running, by: []), [])
        // An empty prefix would cover everything; it covers nothing.
        XCTAssertEqual(LeftOut.covered(running, by: [""]), [])
    }

    func testTheOrderDoesNotDependOnTheOrderCoreAudioListsThem() {
        XCTAssertEqual(
            LeftOut.covered(running, by: ["com.hnc.Discord"]),
            LeftOut.covered(running.reversed(), by: ["com.hnc.Discord"]))
    }

    func testTheSentenceNamesWhatIsLeftOutOrSaysNothingIs() {
        let some = LeftOut.sentence(
            LeftOut.covered(running, by: ["com.example"]), prefixes: ["com.example"])
        XCTAssertTrue(some.contains("Left out now: com.example.Music (pid 1)."), some)
        let none = LeftOut.sentence([], prefixes: ["com.hnc.Discord"])
        XCTAssertTrue(none.contains("nothing is left out now"), none)
        XCTAssertTrue(none.contains("com.hnc.Discord"), none)
    }
}
