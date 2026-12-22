import Foundation

public struct APIError: LocalizedError, Sendable, Equatable {
    public let status: Int
    public let message: String
    public var errorDescription: String? { message }
    public var isUnauthorized: Bool { status == 401 }
}

/// HTTP transport, swappable in tests.
public protocol HTTPTransport: Sendable {
    func send(_ request: URLRequest) async throws -> (Data, HTTPURLResponse)
}

public struct URLSessionTransport: HTTPTransport {
    let session: URLSession
    public init(session: URLSession = .shared) { self.session = session }
    public func send(_ request: URLRequest) async throws -> (Data, HTTPURLResponse) {
        let (data, response) = try await session.data(for: request)
        guard let http = response as? HTTPURLResponse else { throw APIError(status: 0, message: "Respuesta inválida del servidor") }
        return (data, http)
    }
}

/// Client for the CargaMesh CRM server (docs/crm/API.md). One instance per signed-in session.
public final class CRMClient: Sendable {
    public let baseURL: URL
    public let token: String?
    let transport: HTTPTransport

    public init(baseURL: URL, token: String? = nil, transport: HTTPTransport = URLSessionTransport()) {
        self.baseURL = baseURL
        self.token = token
        self.transport = transport
    }

    public func with(token: String) -> CRMClient { CRMClient(baseURL: baseURL, token: token, transport: transport) }

    static let decoder: JSONDecoder = {
        let d = JSONDecoder()
        d.keyDecodingStrategy = .convertFromSnakeCase
        return d
    }()

    static let encoder: JSONEncoder = {
        let e = JSONEncoder()
        e.keyEncodingStrategy = .convertToSnakeCase
        return e
    }()

    // MARK: transport

    public func raw(_ method: String, _ path: String, query: [String: String?] = [:], body: (any Encodable)? = nil,
                    accept: String = "application/json") async throws -> Data {
        var comps = URLComponents(url: baseURL.appending(path: path), resolvingAgainstBaseURL: false)!
        let items = query.compactMap { k, v in v.map { URLQueryItem(name: k, value: $0) } }.sorted { $0.name < $1.name }
        if !items.isEmpty { comps.queryItems = items }
        var req = URLRequest(url: comps.url!, timeoutInterval: 60)
        req.httpMethod = method
        req.setValue(accept, forHTTPHeaderField: "Accept")
        if let token { req.setValue("Bearer \(token)", forHTTPHeaderField: "Authorization") }
        if let body {
            req.setValue("application/json", forHTTPHeaderField: "Content-Type")
            req.httpBody = try Self.encoder.encode(body)
        }
        let data: Data, http: HTTPURLResponse
        do {
            (data, http) = try await transport.send(req)
        } catch let e as APIError {
            throw e
        } catch {
            throw APIError(status: 0, message: "No se pudo conectar con el servidor (\(error.localizedDescription))")
        }
        guard (200..<300).contains(http.statusCode) else { throw Self.error(status: http.statusCode, data: data) }
        return data
    }

    static func error(status: Int, data: Data) -> APIError {
        var message = HTTPURLResponse.localizedString(forStatusCode: status)
        if let obj = try? JSONSerialization.jsonObject(with: data) as? [String: Any] {
            if let detail = obj["detail"] as? String {
                message = detail
            } else if let list = obj["detail"] as? [[String: Any]] {  // FastAPI validation errors
                message = list.map { item in
                    let loc = (item["loc"] as? [Any])?.dropFirst().map { "\($0)" }.joined(separator: ".") ?? ""
                    return "\(loc): \(item["msg"] as? String ?? "inválido")"
                }.joined(separator: "\n")
            }
        }
        if status == 401 { message = "Sesión expirada o credenciales inválidas. \(message)" }
        return APIError(status: status, message: message)
    }

    public func get<T: Decodable>(_ path: String, query: [String: String?] = [:], as: T.Type = T.self) async throws -> T {
        try Self.decoder.decode(T.self, from: try await raw("GET", path, query: query))
    }

    public func send<T: Decodable>(_ method: String, _ path: String, _ body: (any Encodable)? = nil,
                                   query: [String: String?] = [:], as: T.Type = T.self) async throws -> T {
        try Self.decoder.decode(T.self, from: try await raw(method, path, query: query, body: body ?? [String: String]()))
    }

    // MARK: auth

    public func login(email: String, password: String) async throws -> LoginResponse {
        try await send("POST", "/v1/auth/login", ["email": email, "password": password, "client": "macos-app"])
    }
    public func me() async throws -> Me { try await get("/v1/auth/me") }
    public func localSessionInfo() async throws -> LocalSessionInfo { try await get("/v1/auth/local-session") }
    public func localSession(tenantId: String? = nil) async throws -> LoginResponse {
        struct Body: Encodable { let tenantId: String? }
        return try await send("POST", "/v1/auth/local-session", Body(tenantId: tenantId))
    }
    /// True when GET /healthz answers within `timeout` seconds.
    public func isReachable(timeout: TimeInterval = 2) async -> Bool {
        var req = URLRequest(url: baseURL.appending(path: "/healthz"), timeoutInterval: timeout)
        req.httpMethod = "GET"
        guard let (_, http) = try? await transport.send(req) else { return false }
        return http.statusCode == 200
    }
    public func logout() async throws { _ = try await raw("POST", "/v1/auth/logout", body: [String: String]()) }
    public func changePassword(current: String, new: String) async throws {
        let _: OK = try await send("POST", "/v1/auth/password", ["current_password": current, "new_password": new])
    }

    // MARK: dashboard
    public func dashboard() async throws -> Dashboard { try await get("/v1/crm/dashboard") }

    // MARK: customers
    public func customers(q: String = "", limit: Int = 200) async throws -> Page<Customer> {
        try await get("/v1/crm/customers", query: ["q": q, "limit": String(limit)])
    }
    public func customer(_ id: String) async throws -> Customer { try await get("/v1/crm/customers/\(id)") }
    public func createCustomer(_ c: CustomerInput) async throws -> Customer { try await send("POST", "/v1/crm/customers", c) }
    public func updateCustomer(_ id: String, _ c: CustomerInput) async throws -> Customer {
        try await send("PUT", "/v1/crm/customers/\(id)", c)
    }
    public func statement(_ id: String) async throws -> Statement { try await get("/v1/crm/customers/\(id)/statement") }

    // MARK: packages
    public func packages(status: String? = nil, q: String = "", customerId: String? = nil, uninvoiced: Bool = false,
                         limit: Int = 300) async throws -> Page<Package> {
        try await get("/v1/crm/packages", query: ["status": status, "q": q, "customer_id": customerId,
                                                  "uninvoiced": uninvoiced ? "true" : nil, "limit": String(limit)])
    }
    public func package(_ id: String) async throws -> Package { try await get("/v1/crm/packages/\(id)") }
    public func receive(_ input: ReceiveInput) async throws -> ReceiveResult {
        try await send("POST", "/v1/crm/packages/receive", input)
    }
    public func charge(_ id: String, customsValueUsd: Double, dutiesUsd: Double? = nil) async throws -> Package {
        struct Body: Encodable { let customsValueUsd: Double; let dutiesUsd: Double? }
        return try await send("POST", "/v1/crm/packages/\(id)/charges", Body(customsValueUsd: customsValueUsd, dutiesUsd: dutiesUsd))
    }
    public func setStatus(_ id: String, status: String, location: String = "", note: String = "") async throws -> Package {
        try await send("POST", "/v1/crm/packages/\(id)/status", ["status": status, "location": location, "note": note])
    }
    public func hold(_ id: String, reason: String, note: String) async throws -> Package {
        try await send("POST", "/v1/crm/packages/\(id)/hold", ["reason": reason, "note": note])
    }
    public func deliver(_ id: String, to: String, note: String = "", allowUnpaid: Bool = false) async throws -> Package {
        struct Body: Encodable { let deliveredTo: String; let note: String; let allowUnpaid: Bool }
        return try await send("POST", "/v1/crm/packages/\(id)/deliver", Body(deliveredTo: to, note: note, allowUnpaid: allowUnpaid))
    }
    public func addNote(_ id: String, _ text: String) async throws -> Package {
        try await send("POST", "/v1/crm/packages/\(id)/notes", ["body": text])
    }
    public func labelPDF(_ id: String) async throws -> Data {
        try await raw("GET", "/v1/crm/packages/\(id)/label.pdf", accept: "application/pdf")
    }

    // MARK: manifests
    public func manifests(status: String? = nil) async throws -> Page<Manifest> {
        try await get("/v1/crm/manifests", query: ["status": status])
    }
    public func manifest(_ id: String) async throws -> Manifest { try await get("/v1/crm/manifests/\(id)") }
    public func createManifest(carrier: String, flight: String, mawb: String, destination: String) async throws -> Manifest {
        try await send("POST", "/v1/crm/manifests", ["carrier": carrier, "flight_number": flight, "mawb": mawb,
                                                     "destination": destination])
    }
    public func addToManifest(_ id: String, packageIds: [String]) async throws -> Manifest {
        try await send("POST", "/v1/crm/manifests/\(id)/packages", ["package_ids": packageIds])
    }
    public func removeFromManifest(_ id: String, packageId: String) async throws {
        _ = try await raw("DELETE", "/v1/crm/manifests/\(id)/packages/\(packageId)")
    }
    public func advanceManifest(_ id: String, to: String) async throws -> Manifest {
        try await send("POST", "/v1/crm/manifests/\(id)/advance", ["to": to])
    }
    public func manifestCSV(_ id: String) async throws -> Data {
        try await raw("GET", "/v1/crm/manifests/\(id)/export.csv", accept: "text/csv")
    }

    // MARK: invoices & payments
    public func invoices(status: String? = nil, q: String = "", customerId: String? = nil, unpaid: Bool = false,
                         limit: Int = 300) async throws -> Page<Invoice> {
        try await get("/v1/crm/invoices", query: ["status": status, "q": q, "customer_id": customerId,
                                                  "unpaid": unpaid ? "true" : nil, "limit": String(limit)])
    }
    public func invoice(_ id: String) async throws -> Invoice { try await get("/v1/crm/invoices/\(id)") }
    public func createInvoice(_ input: InvoiceInput) async throws -> Invoice { try await send("POST", "/v1/crm/invoices", input) }
    public func invoiceAction(_ id: String, _ action: String) async throws -> Invoice {
        try await send("POST", "/v1/crm/invoices/\(id)/\(action)")
    }
    public func refreshPending() async throws -> JSONValue { try await send("POST", "/v1/crm/invoices/refresh-pending") }
    public func creditNote(_ id: String, reason: String, code: Int, amountDop: String?) async throws -> Invoice {
        struct Body: Encodable { let reason: String; let code: Int; let amountDop: String? }
        return try await send("POST", "/v1/crm/invoices/\(id)/credit-note", Body(reason: reason, code: code, amountDop: amountDop))
    }
    public func voidInvoice(_ id: String, type: String, reason: String) async throws -> Invoice {
        try await send("POST", "/v1/crm/invoices/\(id)/void", ["void_type": type, "reason": reason])
    }
    public func invoicePDF(_ id: String) async throws -> Data {
        try await raw("GET", "/v1/crm/invoices/\(id)/pdf", accept: "application/pdf")
    }
    public func invoiceXML(_ id: String) async throws -> Data {
        try await raw("GET", "/v1/crm/invoices/\(id)/xml", accept: "application/xml")
    }
    public func pay(_ documentId: String, amountDop: String, method: String, reference: String) async throws -> Invoice {
        try await send("POST", "/v1/crm/payments", ["document_id": documentId, "amount_dop": amountDop, "method": method,
                                                    "reference": reference])
    }
    public func voidPayment(_ id: String) async throws -> Invoice { try await send("POST", "/v1/crm/payments/\(id)/void") }

    // MARK: suppliers & expenses
    public func suppliers(kind: String? = nil) async throws -> Page<Supplier> {
        try await get("/v1/crm/suppliers", query: ["kind": kind])
    }
    public func createSupplier(_ s: [String: String]) async throws -> Supplier { try await send("POST", "/v1/crm/suppliers", s) }
    public func expenses(period: String?) async throws -> Page<Expense> {
        try await get("/v1/crm/expenses", query: ["period": period])
    }
    public func createExpense(_ e: ExpenseInput) async throws -> Expense { try await send("POST", "/v1/crm/expenses", e) }
    public func deleteExpense(_ id: String) async throws { _ = try await raw("DELETE", "/v1/crm/expenses/\(id)") }

    // MARK: received e-CF (invoices suppliers send us)
    public func receivedEcf(status: String? = nil, q: String? = nil) async throws -> ReceivedEcfPage {
        try await get("/v1/crm/received-ecf", query: ["status": status, "q": q])
    }
    public func receivedEcfDetail(_ id: String) async throws -> ReceivedEcf { try await get("/v1/crm/received-ecf/\(id)") }
    public func decideReceivedEcf(_ id: String, _ decision: ReceivedEcfDecision) async throws -> ReceivedEcf {
        try await send("POST", "/v1/crm/received-ecf/\(id)/decision", decision)
    }
    public func resendReceivedEcf(_ id: String) async throws -> ReceivedEcf { try await send("POST", "/v1/crm/received-ecf/\(id)/resend") }
    public func receiverAddress() async throws -> ReceiverAddress { try await get("/v1/crm/received-ecf-address") }

    // MARK: reports (DGII)
    public func taxReport(_ code: String, period: String) async throws -> TaxReport {
        try await get("/v1/crm/reports/\(code)", query: ["period": period])
    }
    public func taxReportFile(_ code: String, period: String) async throws -> Data {
        try await raw("GET", "/v1/crm/reports/\(code)", query: ["period": period, "format": "txt"], accept: "text/plain")
    }
    public func itbis(period: String) async throws -> JSONValue { try await get("/v1/crm/reports/itbis", query: ["period": period]) }
    public func aging() async throws -> JSONValue { try await get("/v1/crm/reports/aging") }
    public func salesBook(from: String, to: String) async throws -> JSONValue {
        try await get("/v1/crm/reports/sales-book", query: ["date_from": from, "date_to": to])
    }

    // MARK: settings & admin
    public func company() async throws -> Company { try await get("/v1/crm/settings/company") }
    public func saveCompany(_ c: Company) async throws -> Company {
        try await send("PUT", "/v1/crm/settings/company", CompanyBody(c))
    }
    public func installCertificate(p12: Data, password: String) async throws -> Company {
        try await send("POST", "/v1/crm/settings/certificate", ["p12_base64": p12.base64EncodedString(), "password": password])
    }
    public func ncfRanges() async throws -> Page<NcfRange> { try await get("/v1/crm/settings/ncf-ranges") }
    public func addNcfRange(type: Int, from: Int, to: Int, expires: String, ref: String) async throws -> NcfRange {
        struct Body: Encodable { let ecfType, seqFrom, seqTo: Int; let expiresOn, authorizationRef: String }
        return try await send("POST", "/v1/crm/settings/ncf-ranges",
                              Body(ecfType: type, seqFrom: from, seqTo: to, expiresOn: expires, authorizationRef: ref))
    }
    public func deactivateRange(_ id: String) async throws -> NcfRange {
        try await send("POST", "/v1/crm/settings/ncf-ranges/\(id)/deactivate")
    }
    public func fxRates() async throws -> Page<FxRate> { try await get("/v1/crm/settings/fx-rates") }
    public func setFxRate(day: String, usdDop: String) async throws -> FxRate {
        try await send("PUT", "/v1/crm/settings/fx-rates", ["day": day, "usd_dop": usdDop])
    }
    public func users() async throws -> Page<User> { try await get("/v1/crm/users") }
    public func createUser(email: String, name: String, role: String, password: String) async throws -> User {
        try await send("POST", "/v1/crm/users", ["email": email, "full_name": name, "role": role, "password": password])
    }
    public func updateUser(_ u: User) async throws -> User {
        struct Body: Encodable { let email, fullName, role: String; let active: Bool; let branchId: String? }
        return try await send("PUT", "/v1/crm/users/\(u.id)",
                              Body(email: u.email, fullName: u.fullName, role: u.role, active: u.active, branchId: u.branchId))
    }
    public func branches() async throws -> Page<Branch> { try await get("/v1/crm/branches") }

    // MARK: CargaMesh (AI agents)
    public func aiStatus() async throws -> AIStatus { try await get("/v1/ai/status") }
    public func aiRuns(status: String? = nil, limit: Int = 200) async throws -> Page<AIRun> {
        try await get("/v1/ai/runs", query: ["status": status, "limit": String(limit)])
    }
    public func aiRun(_ id: String) async throws -> AIRunDetail { try await get("/v1/ai/runs/\(id)") }
    public func aiApprovals(status: String = "pending") async throws -> Page<AIApproval> {
        try await get("/v1/ai/approvals", query: ["status": status])
    }
    public func aiDecide(_ id: String, approve: Bool, comment: String, overrideUsd: Double?) async throws {
        struct Body: Encodable { let decision, comment: String; let customsValueOverrideUsd: Double? }
        _ = try await raw("POST", "/v1/ai/approvals/\(id)/decision",
                          body: Body(decision: approve ? "approve" : "reject", comment: comment, customsValueOverrideUsd: overrideUsd))
    }
    /// Local mode only: run N synthetic Miami scans through the agents.
    public func aiDemoBatch(limit: Int) async throws -> JSONValue { try await send("POST", "/v1/ai/batches/demo", ["limit": limit]) }
}

/// Explicit keys: convertToSnakeCase would turn `includeEcfIn607` into `include_ecf_in607`.
struct CompanyBody: Encodable {
    let c: Company
    init(_ c: Company) { self.c = c }
    enum K: String, CodingKey {
        case rnc, legal_name, trade_name, address, municipio_code, provincia_code, phone, email, website,
             economic_activity, dgii_environment, include_ecf_in_607, duties_billing_indicator, auto_issue_on_billing,
             invoice_footer
    }
    func encode(to encoder: Encoder) throws {
        var k = encoder.container(keyedBy: K.self)
        try k.encode(c.rnc, forKey: .rnc); try k.encode(c.legalName, forKey: .legal_name)
        try k.encode(c.tradeName, forKey: .trade_name); try k.encode(c.address, forKey: .address)
        try k.encode(c.municipioCode, forKey: .municipio_code); try k.encode(c.provinciaCode, forKey: .provincia_code)
        try k.encode(c.phone, forKey: .phone); try k.encode(c.email, forKey: .email); try k.encode(c.website, forKey: .website)
        try k.encode(c.economicActivity, forKey: .economic_activity)
        try k.encode(c.dgiiEnvironment, forKey: .dgii_environment)
        try k.encode(c.includeEcfIn607, forKey: .include_ecf_in_607)
        try k.encode(c.dutiesBillingIndicator, forKey: .duties_billing_indicator)
        try k.encode(c.autoIssueOnBilling, forKey: .auto_issue_on_billing)
        try k.encode(c.invoiceFooter, forKey: .invoice_footer)
    }
}
