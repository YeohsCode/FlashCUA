import Foundation

/// The local launcher publishes one private file after model warm-up.
/// Pin its contents across reconnects. Never fall back to ~/live or a relay.
struct LocalEndpoint: Decodable {
    let relay: String
    let key: String
    let asr: String

    static func read(_ path: String) -> LocalEndpoint? {
        guard path.hasPrefix("/"), !path.utf8.contains(0) else { return nil }
        let descriptor = open(path, O_RDONLY | O_CLOEXEC | O_NOFOLLOW | O_NONBLOCK)
        guard descriptor >= 0 else { return nil }
        let handle = FileHandle(fileDescriptor: descriptor, closeOnDealloc: true)
        var info = stat()
        guard fstat(descriptor, &info) == 0, info.st_uid == geteuid(),
              (info.st_mode & S_IFMT) == S_IFREG, info.st_mode & 0o077 == 0,
              let data = try? handle.read(upToCount: 4097), data.count <= 4096,
              let endpoint = try? JSONDecoder().decode(Self.self, from: data),
              endpoint.asr == "0", !endpoint.key.isEmpty, !endpoint.key.utf8.contains(0),
              endpoint.relay.hasPrefix("127.0.0.1:"),
              let port = UInt16(endpoint.relay.dropFirst("127.0.0.1:".count)),
              port > 0, endpoint.relay == "127.0.0.1:\(port)" else { return nil }
        return endpoint
    }
}
