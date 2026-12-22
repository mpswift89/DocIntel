import Foundation
import Testing
@testable import CRMKit

/// Fixtures/ai_samples.json is real orchestrator output (synthetic eval cases GC43 value discrepancy, GC35 restricted
/// supplement), captured with approval_view() and run_summary()+state+steps. Regenerate it if those shapes change.
@Test func decodesRealApprovalsAndRuns() throws {
    let url = try #require(Bundle.module.url(forResource: "ai_samples", withExtension: "json", subdirectory: "Fixtures"))
    let root = try JSONSerialization.jsonObject(with: Data(contentsOf: url)) as! [String: [String: Any]]
    for (caseId, sample) in root {
        let approval = try CRMClient.decoder.decode(AIApproval.self, from: JSONSerialization.data(withJSONObject: sample["approval"]!))
        let run = try CRMClient.decoder.decode(AIRunDetail.self, from: JSONSerialization.data(withJSONObject: sample["run"]!))
        #expect(approval.status == "pending" && !approval.reasons.isEmpty, "\(caseId)")
        let p = try #require(approval.proposal)
        #expect(p.client?.casillero != nil && p.items?.first?.hsCode != nil && p.billing?.totalUsd != nil)
        #expect(run.status == "awaiting_approval" && run.steps.count >= 7)
        #expect(run.steps.last?.status == "interrupt")
        #expect(run.state.scan?.tracking == approval.tracking)
        #expect(run.steps.contains { !($0.toolCalls ?? []).isEmpty })
    }
    #expect(AIVocabulary.reason("value_discrepancy") == "Valor no coincide con la prealerta")
}
