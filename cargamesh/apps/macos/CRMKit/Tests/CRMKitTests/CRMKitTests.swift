import Foundation
import Testing
@testable import CRMKit

/// Replays canned responses and records requests.
final class StubTransport: HTTPTransport, @unchecked Sendable {
    var responses: [(Int, String)]
    var requests: [URLRequest] = []
    init(_ responses: [(Int, String)]) { self.responses = responses }
    func send(_ request: URLRequest) async throws -> (Data, HTTPURLResponse) {
        requests.append(request)
        let (code, body) = responses.removeFirst()
        return (Data(body.utf8), HTTPURLResponse(url: request.url!, statusCode: code, httpVersion: nil, headerFields: nil)!)
    }
}

@Test func decodesInvoiceWithSnakeCaseAndMoneyStrings() async throws {
    let json = """
    {"id":"doc_1","number":"RA-F-2026-000001","ecf_type":32,"encf":"E320000000001","customer_id":"c1","buyer_doc_type":"cedula",
     "buyer_doc":"00100000011","buyer_name":"Lucía (demo)","issue_date":"2026-12-18","due_date":null,"payment_type":1,
     "income_type":"01","fx_usd_dop":"60.50","taxed_dop":"907.50","exempt_dop":"2613.60","non_billable_dop":"0.00",
     "itbis_dop":"163.35","total_dop":"3684.45","total_usd":"60.90","paid_dop":"0.00","credited_dop":"0.00",
     "balance_dop":"3684.45","status":"accepted","dgii_route":"rfce","dgii_environment":"simulator","track_id":null,
     "dgii_code":1,"dgii_messages":[{"valor":"ok","codigo":0}],"sequence_consumed":true,"security_code":"AbC123",
     "signed_at":"2026-12-18T10:00:00Z","qr_url":"https://fc.dgii.gov.do/x","ref_document_id":null,"ref_encf":null,
     "ref_date":null,"ref_code":null,"ref_reason":null,"notes":"","created_by":"admin","created_at":"2026-12-18T10:00:00Z",
     "lines":[{"line_no":1,"package_id":"p1","kind":"freight","description":"Flete","is_service":true,"billing_indicator":1,
     "quantity":"1.00","unit_price_dop":"907.50","amount_dop":"907.50","itbis_dop":"163.35","amount_usd":"15.00"}]}
    """
    let client = CRMClient(baseURL: URL(string: "http://crm")!, token: "cms_x", transport: StubTransport([(200, json)]))
    let inv = try await client.invoice("doc_1")
    #expect(inv.ecfType == 32 && inv.totalDop.decimal == Decimal(string: "3684.45"))
    #expect(inv.isOpen)
    #expect(inv.lines?.first?.billingIndicator == 1)
    #expect(Fmt.dop(inv.itbisDop) == "RD$ 163.35")
}

@Test func sendsBearerTokenQueryAndSnakeCaseBody() async throws {
    let stub = StubTransport([(201, #"{"mode":"manual","id":"pkg_1","hawb":"RA260000001","status":"received_mia"}"#)])
    let client = CRMClient(baseURL: URL(string: "http://crm")!, token: "cms_abc", transport: stub)
    var input = ReceiveInput()
    input.tracking = "1Z999"
    input.weightLb = 2.5
    input.useCargamesh = false
    let r = try await client.receive(input)
    #expect(r.hawb == "RA260000001")
    let req = try #require(stub.requests.first)
    #expect(req.value(forHTTPHeaderField: "Authorization") == "Bearer cms_abc")
    let body = try JSONSerialization.jsonObject(with: req.httpBody!) as! [String: Any]
    #expect(body["weight_lb"] as? Double == 2.5 && body["use_cargamesh"] as? Bool == false)
}

@Test func surfacesServerErrorDetail() async throws {
    let stub = StubTransport([(409, #"{"detail":"no authorized e-NCF range for E32"}"#),
                              (422, #"{"detail":[{"loc":["body","weight_lb"],"msg":"must be > 0"}]}"#)])
    let client = CRMClient(baseURL: URL(string: "http://crm")!, transport: stub)
    await #expect(throws: APIError(status: 409, message: "no authorized e-NCF range for E32")) {
        _ = try await client.invoice("x")
    }
    do {
        _ = try await client.invoice("y")
        Issue.record("expected an error")
    } catch let e as APIError {
        #expect(e.message == "weight_lb: must be > 0")
    }
}

@Test func periodAndManifestFlow() {
    var c = DateComponents(); c.year = 2026; c.month = 3; c.day = 9
    let d = Calendar(identifier: .gregorian).date(from: c)!
    #expect(Fmt.period(d) == "202603")
    #expect(ManifestStatus.next(after: "departed") == "arrived")
    #expect(ManifestStatus.next(after: "distributed") == nil)
}

@Test func companyBodyKeepsDigitKeys() throws {
    let json = #"{"rnc":"900000011","legal_name":"X","trade_name":"X","address":"","municipio_code":"","provincia_code":"","phone":"","email":"","website":"","economic_activity":"","dgii_environment":"simulator","include_ecf_in_607":false,"duties_billing_indicator":4,"auto_issue_on_billing":false,"invoice_footer":""}"#
    let c = try CRMClient.decoder.decode(Company.self, from: Data(json.utf8))
    #expect(c.includeEcfIn607 == false)
    let out = try JSONSerialization.jsonObject(with: CRMClient.encoder.encode(CompanyBody(c))) as! [String: Any]
    #expect(out["include_ecf_in_607"] as? Bool == false && out["legal_name"] as? String == "X")
}
