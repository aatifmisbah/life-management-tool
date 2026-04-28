#!/usr/bin/env swift
// ocr_vision.swift
// Runs Apple's Vision framework OCR on an image and prints the extracted text.
// Usage:  swift ocr_vision.swift /path/to/image.jpg
// Requires: macOS 10.15+, Xcode Command Line Tools

import Foundation
import Vision

guard CommandLine.arguments.count > 1 else {
    fputs("Usage: swift ocr_vision.swift <image_path>\n", stderr)
    exit(1)
}

let imagePath = CommandLine.arguments[1]
let imageURL  = URL(fileURLWithPath: imagePath)

guard let cgImageSource = CGImageSourceCreateWithURL(imageURL as CFURL, nil),
      let cgImage = CGImageSourceCreateImageAtIndex(cgImageSource, 0, nil) else {
    fputs("Error: could not load image at \(imagePath)\n", stderr)
    exit(1)
}

let semaphore = DispatchSemaphore(value: 0)
var lines: [String] = []

let request = VNRecognizeTextRequest { req, err in
    defer { semaphore.signal() }
    guard err == nil,
          let observations = req.results as? [VNRecognizedTextObservation] else { return }
    lines = observations.compactMap { $0.topCandidates(1).first?.string }
}

// .accurate uses the neural-network path — much better for handwriting
request.recognitionLevel          = .accurate
request.usesLanguageCorrection    = true
request.recognitionLanguages      = ["en-US", "en-GB"]

let handler = VNImageRequestHandler(cgImage: cgImage, options: [:])
do {
    try handler.perform([request])
} catch {
    fputs("Error performing OCR: \(error.localizedDescription)\n", stderr)
    exit(1)
}

semaphore.wait()
print(lines.joined(separator: "\n"))
