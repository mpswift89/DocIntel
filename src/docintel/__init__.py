"""docintel: Document Intelligence & Extraction Pipeline.

Pipeline stages (see docs/TUTORIAL.md for the full walkthrough):

    load -> route (digital | scanned) -> [preprocess + OCR] -> lines with ids
         -> LLM structured extraction (fast tier) -> grounding -> math verification
         -> confidence scoring -> decision (auto_approved | needs_review)
         -> [escalate to strong tier when the failure is one a better model can fix]
"""

__version__ = "0.1.0"

# Bump whenever a change can alter extraction results (prompt, schema, thresholds,
# preprocessing). It is stored with every result so outputs stay traceable.
PIPELINE_VERSION = "2026.12.21"
