import Foundation

/// Display formatting (es-DO). Money stays Decimal end to end; it is never converted through Double.
public enum Fmt {
    nonisolated(unsafe) static let dop: NumberFormatter = {
        let f = NumberFormatter()
        f.locale = Locale(identifier: "es_DO")
        f.numberStyle = .decimal
        f.minimumFractionDigits = 2
        f.maximumFractionDigits = 2
        return f
    }()

    public static func dop(_ v: Money?) -> String { "RD$ " + (dop.string(from: (v ?? "0").decimal as NSDecimalNumber) ?? "0.00") }
    public static func dop(_ v: Decimal) -> String { "RD$ " + (dop.string(from: v as NSDecimalNumber) ?? "0.00") }
    public static func usd(_ v: Double?) -> String { v.map { String(format: "US$ %.2f", $0) } ?? "—" }
    public static func lb(_ v: Double?) -> String { v.map { String(format: "%.1f lb", $0) } ?? "—" }

    public static func parseDate(_ s: String?) -> Date? {
        guard let s, !s.isEmpty else { return nil }
        let iso = ISO8601DateFormatter()
        iso.formatOptions = [.withInternetDateTime, .withFractionalSeconds]
        if let d = iso.date(from: s) { return d }
        iso.formatOptions = [.withInternetDateTime]
        if let d = iso.date(from: s) { return d }
        iso.formatOptions = [.withFullDate]
        return iso.date(from: s)
    }

    /// "18/12/2026 10:35" for timestamps, "18/12/2026" for dates.
    public static func date(_ s: String?, time: Bool = true) -> String {
        guard let d = parseDate(s) else { return s ?? "—" }
        return d.formatted(Date.FormatStyle(date: .numeric, time: time && (s?.contains("T") ?? false) ? .shortened : .omitted)
            .locale(Locale(identifier: "es_DO")))
    }

    /// yyyy-MM-dd for the API.
    public static func apiDate(_ d: Date) -> String {
        let f = DateFormatter()
        f.calendar = Calendar(identifier: .gregorian)
        f.locale = Locale(identifier: "en_US_POSIX")
        f.dateFormat = "yyyy-MM-dd"
        return f.string(from: d)
    }

    /// AAAAMM period for DGII reports.
    public static func period(_ d: Date) -> String { String(apiDate(d).prefix(7)).replacingOccurrences(of: "-", with: "") }
}
