import XCTest

@testable import AudioIO

final class BlockFormatTests: XCTestCase {
    func testBlockSizesMatchTheDesign() {
        XCTAssertEqual(BlockFormat.captureBytes, 5760)
        XCTAssertEqual(BlockFormat.playBytes, 1920)
    }
}
