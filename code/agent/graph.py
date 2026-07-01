from langgraph.graph import StateGraph, END
from agent.state import TicketState
from agent.nodes.parser    import parse
from agent.nodes.safety    import safety
from agent.nodes.classifier import classify
from agent.nodes.rewriter  import rewrite
from agent.nodes.retriever import retrieve
from agent.nodes.decider   import decide
from agent.nodes.generator import generate
from agent.nodes.validator import validate


def build_graph():
    builder = StateGraph(TicketState)

    builder.add_node("parse",    parse)
    builder.add_node("safety",   safety)
    builder.add_node("classify", classify)
    builder.add_node("rewrite",  rewrite)
    builder.add_node("retrieve", retrieve)
    builder.add_node("decide",   decide)
    builder.add_node("generate", generate)
    builder.add_node("validate", validate)

    builder.set_entry_point("parse")

    builder.add_edge("parse",    "safety")
    builder.add_edge("safety",   "classify")
    builder.add_edge("classify", "rewrite")
    builder.add_edge("rewrite",  "retrieve")
    builder.add_edge("retrieve", "decide")
    builder.add_edge("decide",   "generate")
    builder.add_edge("generate", "validate")
    builder.add_edge("validate", END)

    return builder.compile()


graph = build_graph()
