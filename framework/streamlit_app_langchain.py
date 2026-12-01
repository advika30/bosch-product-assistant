"""
Streamlit UI for the LangChain version of the Bosch product assistant.

Run from the project root, using the venv that has LangChain + Streamlit:
    framework\\.venv\\Scripts\\python.exe -m streamlit run framework\\streamlit_app_langchain.py
"""
import os
import sys
import json
from pathlib import Path

import pandas as pd

import streamlit as st

sys.path.insert(0, str(Path(__file__).resolve().parent))
from bosch_agent_framework import LangChainBoschAgent, DataLoader, ProductTools  # noqa: E402  (chdirs to framework)

st.set_page_config(page_title="Bosch AI Product Assistant (LangChain)", page_icon="🔧", layout="wide")
MAX_CHAT_TURNS_PER_SESSION = 12  # basic demo guard; not a global/API billing limit


@st.cache_resource
def load_tools():
    conn = DataLoader("bosch_product_catalog_mock.csv", "bosch_catalog.db").load_and_prepare()
    return ProductTools(conn)


def new_agent():
    return LangChainBoschAgent(load_tools(), debug=False)


with st.sidebar:
    st.title("🔧 Bosch Assistant")
    page = st.radio("View", ["Chat", "Evaluation dashboard"], label_visibility="collapsed")

if page == "Evaluation dashboard":
    st.title("Evaluation dashboard")
    st.info("Demo data: this app uses a mock product catalog. Retailer names are catalog examples, not live inventory or current stock information.")
    result_path = Path(__file__).resolve().parent / "eval_results.json"
    if not result_path.exists():
        st.info("No saved evaluation run yet. Run `python framework/run_evals.py` to create one.")
        st.stop()
    try:
        with result_path.open(encoding="utf-8") as f:
            records = json.load(f)
        df = pd.DataFrame(records)
    except (OSError, json.JSONDecodeError, ValueError) as exc:
        st.error(f"Could not read the saved evaluation results: {exc}")
        st.stop()
    if df.empty:
        st.info("The saved evaluation file has no cases.")
        st.stop()

    df["latency_ms"] = pd.to_numeric(df.get("latency_ms"), errors="coerce")
    df["pass_rate_pct"] = df.apply(
        lambda row: 100 * row.get("pass_runs", int(bool(row.get("passed")))) / max(1, row.get("repeat", 1)), axis=1
    )
    total_runs = int(pd.to_numeric(df.get("repeat", 1), errors="coerce").fillna(1).sum())
    passed_runs = int((df["pass_rate_pct"] * pd.to_numeric(df.get("repeat", 1), errors="coerce").fillna(1) / 100).sum())
    c = st.columns(4)
    c[0].metric("Cases", len(df))
    c[1].metric("Runs passed", f"{passed_runs}/{total_runs}")
    c[2].metric("Case pass rate", f"{df['passed'].fillna(False).mean():.0%}")
    c[3].metric("Median latency", f"{df['latency_ms'].median():,.0f} ms" if df["latency_ms"].notna().any() else "n/a")

    tier = df.groupby("tier", as_index=False).agg(
        cases=("id", "count"), pass_rate=("passed", "mean"), median_latency_ms=("latency_ms", "median")
    )
    tier["Pass rate"] = tier["pass_rate"] * 100
    st.subheader("Pass rate by evaluation tier")
    # Keep to Streamlit's stable bar_chart API (some installed versions do not
    # support y_min/y_max keyword arguments).
    st.bar_chart(tier.set_index("tier")[["Pass rate"]])
    st.subheader("Latency by case")
    st.bar_chart(df.set_index("id")[["latency_ms"]])

    st.subheader("Case details")
    show = st.multiselect("Filter by result", ["Passed", "Failed", "Flaky"], default=["Passed", "Failed", "Flaky"])
    visible = df.copy()
    if "Passed" not in show:
        visible = visible[~visible["passed"].fillna(False)]
    if "Failed" not in show and "Flaky" not in show:
        visible = visible[visible["passed"].fillna(False)]
    if "Flaky" not in show:
        visible = visible[~((visible["pass_runs"] > 0) & (visible["pass_runs"] < visible["repeat"]))]
    elif "Failed" not in show:
        visible = visible[(visible["passed"].fillna(False)) | (visible["pass_runs"] > 0)]
    table_columns = [c for c in ["id", "tier", "passed", "pass_runs", "repeat", "latency_ms",
                                  "retrieved_models", "question", "fails"] if c in visible.columns]
    st.dataframe(visible[table_columns],
                 use_container_width=True, hide_index=True)
    with st.expander("Inspect an answer"):
        case_id = st.selectbox("Evaluation case", df["id"].tolist())
        selected = df[df["id"] == case_id].iloc[0]
        st.markdown("**Question**\n\n" + str(selected["question"]))
        st.markdown("**Agent answer**\n\n" + str(selected["answer"]))
        if selected.get("fails"):
            st.error("; ".join(selected["fails"]))
    st.caption(f"Source: {result_path.name}. Rerun the evaluation harness after changing evaluation checks to refresh this dashboard.")
    st.stop()

if not os.getenv("OPENAI_API_KEY"):
    try:
        cloud_key = st.secrets["OPENAI_API_KEY"]
    except (KeyError, FileNotFoundError):
        cloud_key = None
    if cloud_key:
        os.environ["OPENAI_API_KEY"] = str(cloud_key)

if not os.getenv("OPENAI_API_KEY"):
    st.error("OPENAI_API_KEY is not set in this shell. The evaluation dashboard remains available without it.")
    st.stop()

if "agent" not in st.session_state:
    st.session_state.agent = new_agent()  # new agent = new LangGraph thread = fresh memory
    st.session_state.messages = []  # [{role, content, record}]
    st.session_state.chat_turns = 0
if "chat_turns" not in st.session_state:
    st.session_state.chat_turns = 0

with st.sidebar:
    st.caption("LangChain `create_agent` (LangGraph) + shared catalog tools")
    if st.button("New conversation"):
        st.session_state.agent = new_agent()
        st.session_state.messages = []
        st.session_state.chat_turns = 0
        st.rerun()
    show_metrics = st.toggle("Show metrics", value=True)
    st.caption("Metrics are written to framework/langchain_telemetry.jsonl")
    st.markdown("**Try:**")
    for ex in ["How many products are made in Malaysia?",
               "I need an 18V impact wrench with at least 500 ft-lbs of torque under $300.",
               "Do you have the 18V heated jacket in a women's medium?",
               "Which battery fits my drill?"]:
        st.code(ex, language=None)

st.info("Demo data: this app uses a mock product catalog. Retailer names are catalog examples, not live inventory or current stock information.")


def render_metrics(r: dict):
    c = st.columns(6)
    c[0].metric("TTFT", f"{r.get('time_to_first_token_ms') or 0} ms")
    c[1].metric("Latency", f"{r['total_latency_ms']} ms")
    c[2].metric("Tokens in", r["tokens"]["prompt"])
    c[3].metric("Tokens out", r["tokens"]["completion"])
    c[4].metric("LLM calls", r["llm_call_count"])
    c[5].metric("Est. cost", f"${r['cost_usd']:.5f}" if r.get("cost_usd") is not None else "n/a")
    g = r.get("grounding") or {}
    if g.get("retried"):
        st.info("Grounding check: the first draft named " + ", ".join(g.get("ungrounded", []))
                + " without tool evidence, so the answer was regenerated.")
    if r.get("guard_rejections"):
        st.caption(f"Constraint guard corrected {r['guard_rejections']} tool call(s) - see trace.")
    if r.get("forced_answer"):
        st.caption("Tool-round limit reached - answered from the data already retrieved.")
    with st.expander("Trace: model calls, tool calls, guardrails, grounded models"):
        st.json({"llm_calls": r.get("llm_calls", []), "tool_calls": r["tool_calls"],
                 "guard_rejections": r.get("guard_rejections", 0), "grounding": g,
                 "forced_answer": r.get("forced_answer", False),
                 "grounded_model_numbers": r["grounded_model_numbers"]})
    if r.get("error"):
        st.warning(f"Model/API error: {r['error']}")


for m in st.session_state.messages:
    with st.chat_message(m["role"]):
        st.markdown(m["content"])
        if m.get("record") and show_metrics:
            render_metrics(m["record"])

if st.session_state.chat_turns >= MAX_CHAT_TURNS_PER_SESSION:
    st.info(f"This demo session reached its {MAX_CHAT_TURNS_PER_SESSION}-turn limit. Start a new conversation to continue.")

if prompt := st.chat_input("Ask about Bosch, Dremel, RotoZip or CST/berger products...",
                           disabled=st.session_state.chat_turns >= MAX_CHAT_TURNS_PER_SESSION):
    st.session_state.chat_turns += 1
    st.session_state.messages.append({"role": "user", "content": prompt})
    with st.chat_message("user"):
        st.markdown(prompt)

    with st.chat_message("assistant"):
        box = st.empty()
        box.markdown("_Searching catalog..._")
        buf = []

        def on_token(t: str):
            buf.append(t)
            box.markdown("".join(buf) + "▌")

        agent = st.session_state.agent
        try:
            response = agent.chat(prompt, on_token=on_token)
        except Exception as e:  # last-resort guard; agent.chat already handles API errors
            response = f"Error: {e}"
        box.markdown(response)
        record = agent.last_record
        if record and show_metrics:
            render_metrics(record)

    st.session_state.messages.append({"role": "assistant", "content": response, "record": record})
