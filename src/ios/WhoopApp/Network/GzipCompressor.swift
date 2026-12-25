import Foundation
import zlib

/// Minimal RFC 1952 gzip compressor backed by Darwin `zlib` (zero external dependencies).
enum GzipCompressor {
    /// Minimum uncompressed size before applying gzip (tiny payloads gain nothing).
    static let minCompressBytes = 256

    /// Compresses `data` into RFC 1952 gzip bytes. Returns `nil` if compression fails
    /// or if the input is empty.
    static func compress(_ data: Data) -> Data? {
        guard !data.isEmpty else { return nil }

        var stream = z_stream()
        let initStatus = deflateInit2_(
            &stream,
            Z_DEFAULT_COMPRESSION,
            Z_DEFLATED,
            MAX_WBITS + 16, // +16 emits RFC 1952 gzip header + CRC32 trailer
            MAX_MEM_LEVEL,
            Z_DEFAULT_STRATEGY,
            ZLIB_VERSION,
            Int32(MemoryLayout<z_stream>.size)
        )
        guard initStatus == Z_OK else { return nil }
        defer { deflateEnd(&stream) }

        let chunkSize = 16_384
        var output = Data(capacity: min(data.count, chunkSize))

        let status: Int32 = data.withUnsafeBytes { rawBuffer in
            guard let baseAddress = rawBuffer.bindMemory(to: Bytef.self).baseAddress else {
                return Z_DATA_ERROR
            }
            stream.next_in = UnsafeMutablePointer(mutating: baseAddress)
            stream.avail_in = uInt(data.count)

            var outBuffer = [UInt8](repeating: 0, count: chunkSize)
            var deflateStatus: Int32 = Z_OK

            repeat {
                let produced: Int = outBuffer.withUnsafeMutableBytes { outRaw in
                    guard let outPtr = outRaw.bindMemory(to: Bytef.self).baseAddress else {
                        return 0
                    }
                    stream.next_out = outPtr
                    stream.avail_out = uInt(chunkSize)
                    deflateStatus = deflate(&stream, Z_FINISH)
                    return chunkSize - Int(stream.avail_out)
                }
                if produced > 0 {
                    output.append(outBuffer, count: produced)
                }
            } while deflateStatus == Z_OK

            return deflateStatus
        }

        return status == Z_STREAM_END ? output : nil
    }

    /// Returns `(payload, isGzipped)` — uses gzip only when `data.count >= minCompressBytes`
    /// and the compressed payload is strictly smaller than the original.
    static func compressIfBeneficial(_ data: Data) -> (data: Data, isGzipped: Bool) {
        guard data.count >= minCompressBytes,
              let compressed = compress(data),
              compressed.count < data.count else {
            return (data, false)
        }
        return (compressed, true)
    }
}
