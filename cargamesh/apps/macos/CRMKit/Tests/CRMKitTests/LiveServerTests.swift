import Foundation
import Testing
@testable import CRMKit

/// Decodes every endpoint the app uses against a running server with demo data:
///     CRM_LIVE_URL=http://127.0.0.1:8100 CRM_LIVE_EMAIL=… CRM_LIVE_PASSWORD=… swift test
/// (`make macos-live-test` starts a throwaway server and sets these.) Skipped when CRM_LIVE_URL is unset.
@Test(.enabled(if: ProcessInfo.processInfo.environment["CRM_LIVE_URL"] != nil))
func everyScreenDecodesAgainstLiveServer() async throws {
    let env = ProcessInfo.processInfo.environment
    let anon = CRMClient(baseURL: URL(string: env["CRM_LIVE_URL"]!)!)
    let login = try await anon.login(email: env["CRM_LIVE_EMAIL"]!, password: env["CRM_LIVE_PASSWORD"]!)
    let c = anon.with(token: login.token)
    let me = try await c.me()
    #expect(me.permissions.contains("invoices.issue"))

    let dash = try await c.dashboard()
    #expect(dash.receivedLast14Days.count == 14)

    let customers = try await c.customers(limit: 50)
    #expect(!customers.items.isEmpty)
    let customer = try await c.customer(customers.items[0].id)
    #expect(customer.stats != nil)
    _ = try await c.statement(customer.id)

    let packages = try await c.packages(limit: 200)
    #expect(!packages.items.isEmpty)
    for p in packages.items.prefix(25) { _ = try await c.package(p.id) }

    let manifests = try await c.manifests()
    for m in manifests.items { _ = try await c.manifest(m.id) }

    let invoices = try await c.invoices()
    #expect(!invoices.items.isEmpty)
    for i in invoices.items.prefix(10) { _ = try await c.invoice(i.id) }
    let pdf = try await c.invoicePDF(invoices.items[0].id)
    #expect(pdf.starts(with: Data("%PDF".utf8)))

    let period = Fmt.period(.now)
    for code in ["606", "607", "608"] {
        let r = try await c.taxReport(code, period: period)
        let txt = try await c.taxReportFile(code, period: period)
        #expect(String(decoding: txt, as: UTF8.self).hasPrefix("\(code)|"))
        #expect(r.code == code)
    }
    _ = try await c.itbis(period: period)
    _ = try await c.aging()
    _ = try await c.expenses(period: period)
    _ = try await c.suppliers()
    let inbox = try await c.receivedEcf(status: "received")  // the demo data delivers two through the real receiver
    #expect(inbox.items.count == 2 && inbox.pending == 2)
    #expect(try await c.receivedEcfDetail(inbox.items[0].id).xml?.contains("<ECF") == true)
    let approved = try await c.decideReceivedEcf(inbox.items[0].id, ReceivedEcfDecision(decision: "approve"))
    #expect(approved.status == "approved" && approved.expenseId != nil && approved.sentToDgii)
    var no = ReceivedEcfDecision(decision: "reject")
    no.reason = "No corresponde"
    #expect(try await c.decideReceivedEcf(inbox.items[1].id, no).status == "rejected")
    _ = try await c.receiverAddress()
    let company = try await c.company()
    _ = try await c.saveCompany(company)  // round-trips every field
    _ = try await c.ncfRanges()
    _ = try await c.fxRates()
    _ = try await c.users()
    _ = try await c.branches()
    _ = try await c.aiStatus()  // available=false is fine when the orchestrator isn't running

    // write path: a new customer receives a package that gets charged, invoiced and paid
    var input = CustomerInput()
    input.firstName = "Prueba"; input.lastName = "Swift (demo)"; input.docNumber = "00100000053"; input.mobile = "809-555-0123"
    let cust = try await c.createCustomer(input)
    var rec = ReceiveInput()
    rec.tracking = "1ZSWIFT\(Int(Date.now.timeIntervalSince1970))"; rec.weightLb = 3.2; rec.customerId = cust.id
    let received = try await c.receive(rec)
    let charged = try await c.charge(received.id!, customsValueUsd: 75)
    #expect(charged.status == "ready_for_dispatch" && charged.charges != nil)
    let inv = try await c.createInvoice(InvoiceInput(customerId: cust.id, packageIds: [charged.id]))
    #expect(inv.status == "accepted" && inv.ecfType == 32)
    let paid = try await c.pay(inv.id, amountDop: inv.balanceDop, method: "card", reference: "swift")
    #expect(paid.balanceDop == "0.00")
    _ = try await c.addNote(charged.id, "nota desde la app")
    try await c.logout()

    // passwordless local sign-in (the throwaway server runs with APP_ENV=local on loopback)
    #expect(await anon.isReachable())
    let info = try await anon.localSessionInfo()
    #expect(info.available && info.tenants.first?.id == "ruta-azul")
    let local = try await anon.localSession(tenantId: nil)
    #expect(local.tenant.id == "ruta-azul" && local.user.role == "admin")
}
