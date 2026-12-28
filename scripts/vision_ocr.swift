// Local macOS OCR helper. Input is a single PNG on stdin, output is JSON.
import Foundation
import Vision

private struct Block {
    let value: VNRecognizedText
    let rect: CGRect
}

private struct Scan: Encodable {
    let text: String
    let confidence: Float
}

private enum Failure: Error {
    case language, image
}

private func readingOrder(_ blocks: [Block]) -> [Block] {
    // Vision recognizes rotated text in reading order, but its bounding boxes
    // remain in image coordinates. Rotate the boxes before grouping columns.
    guard let first = blocks.first?.rect, let last = blocks.last?.rect else {
        return []
    }
    let vertical = blocks.filter { $0.rect.height > $0.rect.width }.count
    let sideways = vertical * 2 > blocks.count
    let reversed = first.midY + 0.15 < last.midY
    return blocks.map { block in
        let r = block.rect
        let rect: CGRect
        if sideways && first.midX < last.midX {
            rect = CGRect(x: r.minY, y: 1 - r.maxX, width: r.height, height: r.width)
        } else if sideways {
            rect = CGRect(x: 1 - r.maxY, y: r.minX, width: r.height, height: r.width)
        } else if reversed {
            rect = CGRect(x: 1 - r.maxX, y: 1 - r.maxY, width: r.width, height: r.height)
        } else {
            rect = r
        }
        return Block(value: block.value, rect: rect)
    }.sorted { $0.rect.midY > $1.rect.midY }
}

private func recognize(_ data: Data, languages: String) throws -> Scan {
    let codes = [
        "eng": "en-US", "chi_sim": "zh-Hans", "chi_tra": "zh-Hant",
        "fra": "fr-FR", "spa": "es-ES", "deu": "de-DE", "ita": "it-IT",
        "jpn": "ja-JP", "kor": "ko-KR", "por": "pt-BR",
    ]
    let request = VNRecognizeTextRequest()
    request.recognitionLevel = .accurate
    request.usesLanguageCorrection = false
    let supported = try request.supportedRecognitionLanguages()
    request.recognitionLanguages = try languages.split(separator: "+").map {
        guard let code = codes[String($0)], supported.contains(code) else {
            throw Failure.language
        }
        return code
    }
    guard !data.isEmpty, !request.recognitionLanguages.isEmpty else {
        throw Failure.image
    }
    try VNImageRequestHandler(data: data).perform([request])

    // Vision may put a right-aligned price in a different box from its label.
    let blocks: [Block] = (request.results ?? []).compactMap { observation in
        guard let value = observation.topCandidates(1).first else { return nil }
        return Block(value: value, rect: observation.boundingBox)
    }
    var rows: [[Block]] = []
    for block in readingOrder(blocks) {
        if let start = rows.last?.first,
           abs(start.rect.midY - block.rect.midY) <= 0.52 * min(start.rect.height, block.rect.height) {
            rows[rows.count - 1].append(block)
        } else {
            rows.append([block])
        }
    }
    let text = rows.map { row in
        row.sorted { $0.rect.minX < $1.rect.minX }
            .map { $0.value.string }.joined(separator: " ")
    }.joined(separator: "\n")
    let total = blocks.reduce(Float.zero) { $0 + $1.value.confidence }
    return Scan(text: text, confidence: total / Float(max(1, blocks.count)))
}

do {
    let languages = CommandLine.arguments.dropFirst().first ?? "eng"
    let data = FileHandle.standardInput.readDataToEndOfFile()
    let scan = try recognize(data, languages: languages)
    FileHandle.standardOutput.write(try JSONEncoder().encode(scan))
} catch {
    // Keep OCR text and image bytes out of diagnostics.
    FileHandle.standardError.write(Data("Check the image and Vision languages.\n".utf8))
    exit(2)
}
