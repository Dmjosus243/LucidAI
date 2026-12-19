"""Pipeline d'audit : règles -> revue IA -> score -> rapport PDF."""
import pandas as pd
from langgraph.graph import END, StateGraph

from agents.ai_reviewer import review_node
from agents.evidence_officer import officer_node
from agents.risk_sentinel import score_node, sentinel_node


class AuditOrchestrator:
    def __init__(self):
        workflow = StateGraph(dict)
        workflow.add_node("sentinel", sentinel_node)
        workflow.add_node("ai_review", review_node)
        workflow.add_node("score", score_node)
        workflow.add_node("officer", officer_node)
        workflow.set_entry_point("sentinel")
        workflow.add_edge("sentinel", "ai_review")
        workflow.add_edge("ai_review", "score")
        workflow.add_edge("score", "officer")
        workflow.add_edge("officer", END)
        self.app = workflow.compile()

    def run(self, df: pd.DataFrame, filename: str, *, analysis_id: str, report_path: str,
            data_quality: list | None = None, settings=None, file_sha256: str = "") -> dict:
        return self.app.invoke({
            "df": df,
            "filename": filename,
            "analysis_id": analysis_id,
            "report_path": report_path,
            "file_sha256": file_sha256,
            "settings": settings,
            "data_quality": data_quality or [],
            "anomalies": [],
            "risk_score": 0.0,
            "llm_status": "",
        })


orchestrator = AuditOrchestrator()
