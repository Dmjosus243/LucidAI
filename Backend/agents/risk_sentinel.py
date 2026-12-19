from engine.rules_engine import RulesEngine


def sentinel_node(state: dict) -> dict:
    """Applique le moteur déterministe (règles + statistiques + fractionnement)."""
    state["anomalies"] = state.get("anomalies", []) + RulesEngine.detect_anomalies(
        state["df"], state.get("settings")
    )
    return state


def score_node(state: dict) -> dict:
    """Calcule le score final, après la revue IA."""
    state["risk_score"] = RulesEngine.calculate_risk_score(state["anomalies"], len(state["df"]))
    return state
