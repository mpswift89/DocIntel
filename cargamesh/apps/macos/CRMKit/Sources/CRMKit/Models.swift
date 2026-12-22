import Foundation

// Mirrors the JSON produced by services/crm-api/src/crm_api/schemas.py. Keys arrive in snake_case and are decoded
// with .convertFromSnakeCase, so `weight_lb` → `weightLb`. Money arrives as 2-decimal strings: use `.decimal`.
// When the server adds a field, add it here as an optional so older servers keep decoding.

public typealias Money = String

public extension Money {
    var decimal: Decimal { Decimal(string: self, locale: Locale(identifier: "en_US_POSIX")) ?? 0 }
}

public struct Page<T: Decodable & Sendable>: Decodable, Sendable {
    public let items: [T]
    public let total: Int?
}

public struct TenantInfo: Codable, Hashable, Sendable {
    public let id: String
    public let name: String
    public let casilleroPrefix: String
}

public struct User: Codable, Hashable, Identifiable, Sendable {
    public let id: String
    public var email: String
    public var fullName: String
    public var role: String
    public var active: Bool
    public var branchId: String?
    public let lastLoginAt: String?
}

public struct LoginResponse: Decodable, Sendable {
    public let token: String
    public let expiresIn: Int
    public let user: User
    public let tenant: TenantInfo
}

public struct LocalTenant: Codable, Hashable, Identifiable, Sendable {
    public let id: String
    public let name: String
}

/// GET /v1/auth/local-session: passwordless sign-in offered by a local development server to this Mac only.
public struct LocalSessionInfo: Decodable, Sendable {
    public let available: Bool
    public let tenants: [LocalTenant]
}

public struct Me: Decodable, Sendable {
    public let kind: String
    public let role: String?
    public let permissions: [String]
    public let tenant: TenantInfo
    public let user: User?
}

public struct Branch: Codable, Hashable, Identifiable, Sendable {
    public let id: String
    public var code: String
    public var name: String
    public var kind: String
    public var address: String
    public var city: String
    public var province: String
    public var phone: String
    public var active: Bool
}

public struct CustomerStats: Codable, Hashable, Sendable {
    public let packagesTotal: Int
    public let packagesInMiami: Int
    public let packagesInTransitOrDr: Int
    public let balanceDop: Money
    public let invoices: Int
}

public struct Customer: Codable, Hashable, Identifiable, Sendable {
    public let id: String
    public let casillero: String
    public var name: String
    public var customerType: String
    public var firstName: String?
    public var lastName: String?
    public var docType: String?
    public var docNumber: String?
    public var fiscalName: String?
    public var wantsFiscalCredit: Bool?
    public var email: String?
    public var phone: String?
    public var mobile: String?
    public var whatsapp: String?
    public var addressLine: String?
    public var sector: String?
    public var city: String?
    public var province: String?
    public var addressReference: String?
    public var branchId: String?
    public var deliveryMode: String?
    public var tier: String?
    public var creditLimitDop: Money?
    public var paymentTermsDays: Int?
    public var status: String
    public var preferredLanguage: String?
    public var marketingOptIn: Bool?
    public var notes: String?
    public let createdAt: String?
    public let stats: CustomerStats?
}

/// Body for POST/PUT /v1/crm/customers (encoded with .convertToSnakeCase).
public struct CustomerInput: Codable, Sendable, Equatable {
    public var customerType = "individual"
    public var firstName = ""
    public var lastName = ""
    public var name = ""
    public var docType = "cedula"
    public var docNumber = ""
    public var fiscalName = ""
    public var wantsFiscalCredit = false
    public var email = ""
    public var phone = ""
    public var mobile = ""
    public var whatsapp = ""
    public var addressLine = ""
    public var sector = ""
    public var city = ""
    public var province = ""
    public var addressReference = ""
    public var branchId: String?
    public var deliveryMode = "pickup"
    public var tier = "standard"
    public var creditLimitDop = "0"
    public var paymentTermsDays = 0
    public var status = "active"
    public var preferredLanguage = "es"
    public var marketingOptIn = false
    public var notes = ""

    public init() {}

    public init(_ c: Customer) {
        customerType = c.customerType; firstName = c.firstName ?? ""; lastName = c.lastName ?? ""; name = c.name
        docType = c.docType ?? "cedula"; docNumber = c.docNumber ?? ""; fiscalName = c.fiscalName ?? ""
        wantsFiscalCredit = c.wantsFiscalCredit ?? false; email = c.email ?? ""; phone = c.phone ?? ""
        mobile = c.mobile ?? ""; whatsapp = c.whatsapp ?? ""; addressLine = c.addressLine ?? ""
        sector = c.sector ?? ""; city = c.city ?? ""; province = c.province ?? ""
        addressReference = c.addressReference ?? ""; branchId = c.branchId; deliveryMode = c.deliveryMode ?? "pickup"
        tier = c.tier ?? "standard"; creditLimitDop = c.creditLimitDop ?? "0"; paymentTermsDays = c.paymentTermsDays ?? 0
        status = c.status; preferredLanguage = c.preferredLanguage ?? "es"; marketingOptIn = c.marketingOptIn ?? false
        notes = c.notes ?? ""
    }
}

public struct StatementEntry: Codable, Hashable, Sendable {
    public let date: String
    public let kind: String
    public let reference: String
    public let encf: String
    public let amountDop: Money
    public let balanceDop: Money
}

public struct Statement: Decodable, Sendable {
    public let entries: [StatementEntry]
    public let balanceDop: Money
}

public struct TrackingEvent: Codable, Hashable, Identifiable, Sendable {
    public let id: Int
    public let status: String
    public let location: String
    public let description: String
    public let actor: String
    public let `public`: Bool
    public let ts: String?
}

public struct PackageNote: Codable, Hashable, Sendable {
    public let author: String
    public let body: String
    public let createdAt: String?
}

public struct ChargeSheet: Codable, Hashable, Sendable {
    public let number: String
    public let lines: JSONValue
    public let totalUsd: Double
    public let totalDop: Double
    public let approvalId: String?
}

public struct InvoiceRef: Codable, Hashable, Sendable {
    public let id: String
    public let number: String
    public let encf: String
    public let status: String
    public let totalDop: Money
    public let balanceDop: Money
}

public struct PackageCustomer: Codable, Hashable, Sendable {
    public let id: String
    public let name: String
    public let casillero: String
    public let phone: String?
    public let deliveryMode: String?
}

public struct Package: Codable, Hashable, Identifiable, Sendable {
    public let id: String
    public let tracking: String
    public let hawb: String?
    public let carrier: String?
    public let customerId: String?
    public let casillero: String?
    public let status: String
    public let holdReason: String?
    public let supplierId: String?
    public let merchant: String?
    public let description: String?
    public let purchaseDate: String?
    public let pieces: Int?
    public let weightLb: Double
    public let lengthIn: Double?
    public let widthIn: Double?
    public let heightIn: Double?
    public let volumetricLb: Double?
    public let billableLb: Double?
    public let declaredValueUsd: Double?
    public let invoiceValueUsd: Double?
    public let customsValueUsd: Double?
    public let dutiesUsd: Double?
    public let categories: [String]
    public let reviewReasons: [String]
    public let billingTotalUsd: Double?
    public let billingInvoiceId: String?
    public let fiscalDocumentId: String?
    public let warehouseLocation: String?
    public let branchId: String?
    public let manifestId: String?
    public let customsRef: String?
    public let source: String?
    public let receivedAt: String?
    public let deliveredAt: String?
    public let deliveredTo: String?
    // list extras
    public let customerName: String?
    // detail extras
    public let events: [TrackingEvent]?
    public let notes: [PackageNote]?
    public let charges: ChargeSheet?
    public let invoice: InvoiceRef?
    public let customer: PackageCustomer?
    public let supplierName: String?
    public let manifestNumber: String?
}

public struct ReceiveInput: Codable, Sendable {
    public var tracking = ""
    public var weightLb: Double = 1
    public var lengthIn: Double?
    public var widthIn: Double?
    public var heightIn: Double?
    public var pieces = 1
    public var customerId: String?
    public var consigneeLabel = ""
    public var merchant = ""
    public var supplierId: String?
    public var description = ""
    public var declaredValueUsd: Double?
    public var purchaseDate: String?
    public var warehouseLocation = ""
    public var useCargamesh = false
    public init() {}
}

/// POST /packages/receive answers either the package (manual) or a CargaMesh run id.
public struct ReceiveResult: Decodable, Sendable {
    public let mode: String
    public let runId: String?
    public let id: String?
    public let hawb: String?
    public let status: String?
}

public struct Manifest: Codable, Hashable, Identifiable, Sendable {
    public let id: String
    public let number: String
    public let mode: String
    public let mawb: String
    public let carrier: String
    public let flightNumber: String
    public let origin: String
    public let destination: String
    public let status: String
    public let departureAt: String?
    public let arrivalAt: String?
    public let notes: String?
    public let createdBy: String?
    public let createdAt: String?
    public let packages: Int?
    public let weightLb: Double?
    public let billableLb: Double?
    public let pieces: Int?
    public let items: [Package]?
}

public struct Supplier: Codable, Hashable, Identifiable, Sendable {
    public let id: String
    public var name: String
    public var kind: String
    public var country: String
    public var rnc: String
    public var docType: String
    public var website: String
    public var email: String
    public var phone: String
    public var defaultExpenseType: String
    public var notes: String
    public var active: Bool
}

public struct Certificate: Codable, Hashable, Sendable {
    public let installed: Bool
    public let subject: String
    public let expiresAt: String?
    public let isTest: Bool
}

public struct Company: Codable, Hashable, Sendable {
    public var rnc: String
    public var legalName: String
    public var tradeName: String
    public var address: String
    public var municipioCode: String
    public var provinciaCode: String
    public var phone: String
    public var email: String
    public var website: String
    public var economicActivity: String
    public var dgiiEnvironment: String
    public var includeEcfIn607: Bool
    public var dutiesBillingIndicator: Int
    public var autoIssueOnBilling: Bool
    public var invoiceFooter: String
    public var certificate: Certificate?
}

public struct NcfRange: Codable, Hashable, Identifiable, Sendable {
    public let id: String
    public let ecfType: Int
    public let seqFrom: Int
    public let seqTo: Int
    public let nextSeq: Int
    public let remaining: Int
    public let expiresOn: String?
    public let active: Bool
    public let authorizationRef: String
}

public struct FxRate: Codable, Hashable, Sendable {
    public let day: String
    public let usdDop: Money
    public let source: String
}

public struct InvoiceLine: Codable, Hashable, Sendable {
    public let lineNo: Int
    public let packageId: String?
    public let kind: String
    public let description: String
    public let isService: Bool
    public let billingIndicator: Int
    public let quantity: Money
    public let unitPriceDop: Money
    public let amountDop: Money
    public let itbisDop: Money
    public let amountUsd: Money
}

public struct Payment: Codable, Hashable, Identifiable, Sendable {
    public let id: String
    public let documentId: String
    public let customerId: String?
    public let paidOn: String?
    public let method: String
    public let amountDop: Money
    public let reference: String
    public let receivedBy: String
    public let voided: Bool
}

public struct DgiiMessage: Codable, Hashable, Sendable {
    public let codigo: JSONValue?
    public let valor: String?
}

public struct Invoice: Codable, Hashable, Identifiable, Sendable {
    public let id: String
    public let number: String
    public let ecfType: Int
    public let encf: String
    public let customerId: String?
    public let buyerDocType: String?
    public let buyerDoc: String?
    public let buyerName: String
    public let issueDate: String?
    public let dueDate: String?
    public let paymentType: Int
    public let fxUsdDop: Money
    public let taxedDop: Money
    public let exemptDop: Money
    public let nonBillableDop: Money
    public let itbisDop: Money
    public let totalDop: Money
    public let totalUsd: Money
    public let paidDop: Money
    public let creditedDop: Money
    public let balanceDop: Money
    public let status: String
    public let dgiiRoute: String?
    public let dgiiEnvironment: String?
    public let trackId: String?
    public let dgiiMessages: [DgiiMessage]
    public let securityCode: String?
    public let signedAt: String?
    public let qrUrl: String?
    public let refEncf: String?
    public let refReason: String?
    public let notes: String?
    public let createdBy: String?
    public let createdAt: String?
    // detail extras
    public let lines: [InvoiceLine]?
    public let payments: [Payment]?
    public let packageIds: [String]?
    public let creditNotes: [Invoice]?

    public var typeName: String { EcfType.name(ecfType) }
    public var isOpen: Bool { ecfType != 34 && ["signed", "sent", "accepted", "accepted_conditional"].contains(status) && balanceDop.decimal > 0 }
}

public struct InvoiceInput: Codable, Sendable {
    public var customerId: String
    public var packageIds: [String]
    public var ecfType: Int?
    public var paymentType = 1
    public var dueDate: String?
    public var notes = ""
    public var issueNow = true
    public init(customerId: String, packageIds: [String]) { self.customerId = customerId; self.packageIds = packageIds }
}

public struct Expense: Codable, Hashable, Identifiable, Sendable {
    public let id: String
    public let supplierId: String
    public let supplierName: String
    public let ncf: String
    public let issuedOn: String?
    public let paidOn: String?
    public let expenseType: String
    public let servicesDop: Money
    public let goodsDop: Money
    public let itbisDop: Money
    public let itbisWithheldDop: Money
    public let isrWithheldDop: Money
    public let paymentForm: String
    public let description: String
}

/// An electronic invoice a supplier delivered to this company's receiver.
public struct ReceivedEcf: Decodable, Hashable, Identifiable, Sendable {
    public struct Line: Decodable, Hashable, Sendable {
        public let name: String
        public let quantity: String
        public let amount: Money
    }
    public let id: String
    public let issuerRnc: String
    public let issuerName: String
    public let ecfType: Int
    public let encf: String
    public let issueDate: String?
    public let servicesDop: Money
    public let goodsDop: Money
    public let itbisDop: Money
    public let totalDop: Money
    public let status: String  // received | approved | rejected
    public let rejectReason: String
    public let decidedBy: String
    public let decidedAt: String?
    public let sentToDgii: Bool
    public let sentToSupplier: Bool
    public let deliveryError: String
    public let expenseId: String?
    public let trustNote: String
    public let signerSubject: String
    public let receivedAt: String?
    public let lines: [Line]
    public let xml: String?
}

public struct ReceivedEcfPage: Decodable, Sendable {
    public let items: [ReceivedEcf]
    public let pending: Int
}

public struct ReceivedEcfDecision: Encodable, Sendable {
    public var decision: String
    public var reason = ""
    public var createExpense = true
    public var expenseType = "02"
    public var paymentForm = "04"
    public init(decision: String) { self.decision = decision }
}

public struct ReceiverAddress: Decodable, Sendable {
    public let baseUrl: String
    public let ready: Bool
    public let problems: [String]
}

public struct ExpenseInput: Codable, Sendable {
    public var supplierId = ""
    public var ncf = ""
    public var ncfModified = ""
    public var issuedOn = ""
    public var paidOn: String?
    public var expenseType = "02"
    public var servicesDop = "0"
    public var goodsDop = "0"
    public var itbisDop = "0"
    public var itbisWithheldDop = "0"
    public var itbisToCostDop = "0"
    public var isrWithholdingType = ""
    public var isrWithheldDop = "0"
    public var paymentForm = "02"
    public var description = ""
    public init() {}
}

public struct TaxReport: Decodable, Sendable {
    public let code: String
    public let period: String
    public let rnc: String
    public let count: Int
    public let rows: [[String]]
    public let warnings: [String]
    public let summary: JSONValue
    public let fileName: String
}

public struct DailyCount: Codable, Hashable, Sendable {
    public let day: String
    public let count: Int
}

public struct Dashboard: Decodable, Sendable {
    public let packagesByStatus: [String: Int]
    public let receivedLast14Days: [DailyCount]
    public let inMiami: Int
    public let inTransit: Int
    public let inCustoms: Int
    public let readyForPickup: Int
    public let onHold: Int
    public let awaitingApproval: Int
    public let invoicedMonthDop: Money
    public let itbisMonthDop: Money
    public let collectedMonthDop: Money
    public let receivableDop: Money
    public let invoicesPendingDgii: Int
    public let invoicesRejected: Int
    public let openManifests: Int
    public let customers: Int
}

public struct AIRun: Decodable, Hashable, Identifiable, Sendable {
    public let id: String
    public let tenantId: String?
    public let batchId: String?
    public let tracking: String?
    public let status: String
    public let outcome: String?
    public let currentNode: String?
    public let error: String?
    public let casillero: String?
    public let clientName: String?
    public let customsValueUsd: Double?
    public let dutiesUsd: Double?
    public let billingTotalUsd: Double?
    public let reviewReasons: [String]?
    public let holdReason: String?
    public let categories: [String]?
    public let llmCostUsd: Double?
    public let durationMs: Double?
    public let createdAt: String?
    public let updatedAt: String?
}

/// GET /v1/ai/runs/{id}: the summary plus the agents' full state and every step they took.
public struct AIRunDetail: Decodable, Sendable {
    public let id: String
    public let tracking: String?
    public let status: String
    public let outcome: String?
    public let currentNode: String?
    public let error: String?
    public let durationMs: Double?
    public let llmCostUsd: Double?
    public let createdAt: String?
    public let state: AIRunState
    public let steps: [AIStep]
}

public struct AIRunState: Decodable, Sendable {
    public let scan: AIScan?
    public let carrier: String?
    public let client: AIClient?
    public let packageId: String?
    public let prealert: AIPrealert?
    public let invoice: AIInvoice?
    public let declaredValueUsd: Double?
    public let invoiceValueUsd: Double?
    public let customsValueUsd: Double?
    public let valueSource: String?
    public let items: [AIItem]?
    public let reviewReasons: [String]?
    public let reviewNotes: [String]?
    public let duties: AIDuties?
    public let billing: AIBilling?
    public let hold: AIHold?
    public let approval: AIDecisionRecord?
    public let notification: JSONValue?
    public let outcome: String?
}

public struct AIScan: Decodable, Hashable, Sendable {
    public let tracking: String
    public let weightLb: Double?
    public let lengthIn: Double?
    public let widthIn: Double?
    public let heightIn: Double?
    public let consigneeLabel: String?
    public let description: String?
    public let merchant: String?
    public let receivedAt: String?
}

public struct AIClient: Decodable, Hashable, Sendable {
    public let id: String?
    public let casillero: String?
    public let name: String?
    public let email: String?
    public let phone: String?
    public let cedula: String?
    public let tier: String?
}

public struct AIPrealert: Decodable, Hashable, Sendable {
    public let id: String?
    public let merchant: String?
    public let declaredValueUsd: Double?
    public let description: String?
    public let invoiceText: String?
    public let createdAt: String?
}

public struct AIInvoice: Decodable, Hashable, Sendable {
    public let merchant: String?
    public let invoiceNo: String?
    public let currency: String?
    public let fxToUsd: Double?
    public let subtotal: Double?
    public let discount: Double?
    public let tax: Double?
    public let shipping: Double?
    public let total: Double?
    public let customsValueUsd: Double?
    public let confidence: Double?
    public let warnings: [String]?
    public let parser: String?
}

public struct AIItem: Decodable, Hashable, Sendable {
    public let description: String
    public let qty: Double?
    public let valueUsd: Double?
    public let category: String?
    public let hsCode: String?
    public let arancel: Double?
    public let isc: Double?
    public let itbisExempt: Bool?
    public let restriction: String?
    public let restrictionNote: String?
    public let confidence: Double?
    public let evidence: [String]?
}

public struct AIDuties: Decodable, Hashable, Sendable {
    public let customsValueUsd: Double?
    public let freightUsd: Double?
    public let deMinimisApplied: Bool?
    public let arancelUsd: Double?
    public let iscUsd: Double?
    public let itbisUsd: Double?
    public let totalDutiesUsd: Double?
    public let rulesVersion: String?
}

public struct AIBilling: Decodable, Hashable, Sendable {
    public let actualLb: Double?
    public let volumetricLb: Double?
    public let billableLb: Double?
    public let freightUsd: Double?
    public let fuelUsd: Double?
    public let handlingUsd: Double?
    public let insuranceUsd: Double?
    public let serviceItbisUsd: Double?
    public let dutiesUsd: Double?
    public let totalUsd: Double?
    public let totalDop: Double?
    public let fxDopPerUsd: Double?
}

public struct AIHold: Decodable, Hashable, Sendable {
    public let reason: String?
    public let note: String?
}

public struct AIDecisionRecord: Decodable, Hashable, Sendable {
    public let decision: String?
    public let approver: String?
    public let comment: String?
    public let customsValueOverrideUsd: Double?
}

public struct AIToolCall: Decodable, Hashable, Sendable {
    public let server: String?
    public let tool: String?
    public let ok: Bool?
    public let code: String?
    public let error: String?
    public let latencyMs: Double?
}

public struct AILLMCall: Decodable, Hashable, Sendable {
    public let task: String?
    public let provider: String?
    public let model: String?
    public let fallback: Bool?
    public let latencyMs: Double?
    public let costUsd: Double?
}

public struct AIStep: Decodable, Hashable, Identifiable, Sendable {
    public let id: String
    public let node: String
    public let label: String
    public let status: String
    public let summary: String
    public let startedAt: String?
    public let durationMs: Double?
    public let toolCalls: [AIToolCall]?
    public let llmCalls: [AILLMCall]?
    public let next: String?
}

/// What the agents propose to write once a human approves (orchestrator/agents/review.py).
public struct AIProposal: Decodable, Hashable, Sendable {
    public let packageId: String?
    public let client: AIClient?
    public let declaredValueUsd: Double?
    public let invoiceValueUsd: Double?
    public let customsValueUsd: Double?
    public let valueSource: String?
    public let reviewNotes: [String]?
    public let items: [AIItem]?
    public let duties: AIDuties?
    public let billing: AIBilling?
    public let invoice: AIInvoice?
    public let invoiceText: String?
}

public struct AIApproval: Decodable, Hashable, Identifiable, Sendable {
    public let id: String
    public let runId: String
    public let tracking: String?
    public let status: String
    public let reasons: [String]
    public let summary: String?
    public let proposal: AIProposal?
    public let decision: AIDecisionRecord?
    public let createdAt: String?
    public let decidedAt: String?
}

public struct AIMetrics: Decodable, Sendable {
    public let total: Int
    public let byStatus: [String: Int]
    public let byOutcome: [String: Int]?
    public let finished: Int?
    public let avgDurationMs: Double?
    public let llmCostUsd: Double?
    public let toolCalls: Int?
}

public struct AIStatus: Decodable, Sendable {
    public let available: Bool
    public let detail: JSONValue?
    public let metrics: AIMetrics?
}

/// Spanish labels for what the agents produce.
public enum AIVocabulary {
    public static let reasons: [String: String] = [
        "value_discrepancy": "Valor no coincide con la prealerta",
        "restricted_item": "Artículo restringido (requiere permiso)",
        "commercial_quantity": "Cantidad comercial",
        "split_shipment_suspected": "Posible fraccionamiento de envío",
        "low_classification_confidence": "Clasificación arancelaria dudosa",
        "high_value_bill": "Cobro de alto valor",
        "low_invoice_confidence": "Factura difícil de leer",
        "value_override": "Valor editado por una persona",
        "no_invoice_declared_only": "Sin factura: solo valor declarado",
    ]
    public static func reason(_ r: String) -> String { reasons[r] ?? r.replacingOccurrences(of: "_", with: " ") }

    public static let runStatus: [String: String] = [
        "queued": "En cola", "running": "Procesando", "awaiting_approval": "Esperando aprobación",
        "completed": "Completado", "held": "Retenido", "failed": "Falló",
    ]
    public static func status(_ s: String) -> String { runStatus[s] ?? s }

    public static let restriction: [String: String] = [
        "none": "Sin restricción", "restricted": "Restringido", "prohibited": "Prohibido",
    ]
    public static let valueSource: [String: String] = [
        "invoice": "Factura del comercio", "declared": "Valor declarado por el cliente", "override": "Editado por revisor",
    ]
}

public struct OK: Decodable, Sendable { public let ok: Bool? }

// MARK: - vocabularies (labels in Spanish: the app's users are Dominican courier staff)

public enum PackageStatus {
    public static let flow: [String] = [
        "received_mia", "prealert_matched", "invoice_verified", "classified", "valued", "awaiting_approval", "billed",
        "ready_for_dispatch", "manifested", "in_transit", "arrived_dr", "in_customs", "customs_released", "at_branch",
        "out_for_delivery", "delivered", "returned", "on_hold",
    ]
    public static let labels: [String: String] = [
        "received_mia": "Recibido Miami", "prealert_matched": "Prealerta conciliada", "invoice_verified": "Factura verificada",
        "classified": "Clasificado", "valued": "Valorado", "awaiting_approval": "Esperando aprobación", "billed": "Cobrado",
        "ready_for_dispatch": "Listo para enviar", "manifested": "Manifestado", "in_transit": "En vuelo",
        "arrived_dr": "Llegó a RD", "in_customs": "En Aduanas (DGA)", "customs_released": "Liberado por Aduanas",
        "at_branch": "En sucursal", "out_for_delivery": "En ruta de entrega", "delivered": "Entregado",
        "returned": "Devuelto", "on_hold": "Retenido",
    ]
    public static func label(_ s: String) -> String { labels[s] ?? s }
    /// Statuses staff may set by hand from the package screen (manifest steps move the rest in bulk).
    public static let manual: [String] = ["customs_released", "at_branch", "out_for_delivery", "returned"]
    public static let holdReasons: [String: String] = [
        "unidentified_consignee": "Consignatario no identificado", "no_invoice": "Falta factura",
        "invoice_unreadable": "Factura ilegible", "prohibited_item": "Artículo prohibido",
        "rejected_by_reviewer": "Rechazado por revisión", "invalid_scan": "Escaneo inválido",
    ]
}

public enum InvoiceStatus {
    public static let labels: [String: String] = [
        "draft": "Borrador", "signed": "Firmada (sin enviar)", "sent": "Enviada a DGII", "accepted": "Aceptada",
        "accepted_conditional": "Aceptada condicional", "rejected": "Rechazada", "voided": "Anulada",
    ]
    public static func label(_ s: String) -> String { labels[s] ?? s }
}

public enum EcfType {
    public static func name(_ t: Int) -> String {
        switch t {
        case 31: return "Crédito Fiscal (E31)"
        case 32: return "Consumo (E32)"
        case 33: return "Nota de Débito (E33)"
        case 34: return "Nota de Crédito (E34)"
        default: return "e-CF \(t)"
        }
    }
}

public enum ManifestStatus {
    public static let flow = ["open", "closed", "departed", "arrived", "in_customs", "released", "distributed"]
    public static let labels: [String: String] = [
        "open": "Abierto", "closed": "Cerrado", "departed": "Despegó", "arrived": "Llegó a RD",
        "in_customs": "En Aduanas", "released": "Liberado", "distributed": "Distribuido a sucursales",
    ]
    public static func label(_ s: String) -> String { labels[s] ?? s }
    public static func next(after s: String) -> String? {
        guard let i = flow.firstIndex(of: s), i + 1 < flow.count else { return nil }
        return flow[i + 1]
    }
}

/// DGII code tables used by the expense (606) form. Source: docs/dgii/ECF_SPEC_NOTES.md.
public enum DGIICodes {
    public static let expenseTypes: [(String, String)] = [
        ("01", "Gastos de personal"), ("02", "Gastos por trabajos, suministros y servicios"), ("03", "Arrendamientos"),
        ("04", "Gastos de activos fijos"), ("05", "Gastos de representación"), ("06", "Otras deducciones admitidas"),
        ("07", "Gastos financieros"), ("08", "Gastos extraordinarios"), ("09", "Compras y gastos que forman parte del costo de venta"),
        ("10", "Adquisiciones de activos"), ("11", "Gastos de seguros"),
    ]
    public static let paymentForms: [(String, String)] = [
        ("01", "Efectivo"), ("02", "Cheques/transferencias/depósito"), ("03", "Tarjeta crédito/débito"),
        ("04", "Compra a crédito"), ("05", "Permuta"), ("06", "Nota de crédito"), ("07", "Mixto"),
    ]
    public static let voidTypes: [(String, String)] = [
        ("01", "Deterioro de factura preimpresa"), ("02", "Errores de impresión"), ("03", "Impresión defectuosa"),
        ("04", "Corrección de la información"), ("05", "Cambio de productos"), ("06", "Devolución de productos"),
        ("07", "Omisión de productos"), ("08", "Errores en secuencia de NCF"), ("09", "Por cese de operaciones"),
        ("10", "Pérdida o hurto de talonarios"),
    ]
    public static let creditNoteCodes: [(Int, String)] = [
        (1, "Anula el documento completo"), (2, "Corrige texto"), (3, "Corrige montos"), (5, "Reemplazo en contingencia"),
    ]
    public static let paymentMethods: [(String, String)] = [
        ("cash", "Efectivo"), ("card", "Tarjeta"), ("transfer", "Transferencia"), ("check", "Cheque"), ("other", "Otro"),
    ]
}
