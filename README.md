# Bosch Product Assistant

A LangChain product catalog assistant built with Python, LangGraph, SQLite, and Streamlit. It supports structured product search, comparisons, compatibility and replacement questions, plus an evaluation dashboard.

**Demo video:** [Watch the Bosch Product Assistant walkthrough](https://raw.githubusercontent.com/advika30/bosch-product-assistant/refs/heads/main/bosch-assistant-demo.mp4) · [Source code](https://github.com/advika30/bosch-product-assistant)

**Live app:** [Open the Streamlit demo](https://bosch-assistant-demo.streamlit.app/) *(currently private while being validated)*

## Demo data

The catalog is mock data. Retailer names and prices are sample data; the app does not report live inventory or current availability. Chat requires an OpenAI API key and API usage may incur charges.

## Run locally

Requires Python 3.11+ and an OpenAI API key. From the project root:

    python3 -m venv framework/.venv
    framework/.venv/bin/python -m pip install -r framework/requirements.txt
    export OPENAI_API_KEY=your-key
    framework/.venv/bin/python -m streamlit run framework/streamlit_app_langchain.py

SQLite is generated from the included CSV on startup. The Evaluation dashboard reads the saved evaluation report and does not need an API key.

## Deploy free

Deploy on Streamlit Community Cloud using framework/streamlit_app_langchain.py and Python 3.12. Add OPENAI_API_KEY in Streamlit Secrets. Hosting may be free; OpenAI API requests are separately billed. The current deployment is private while API-key configuration and chat behavior are validated. Before making it public, confirm the rotated key works and review provider usage limits. Use viewer restrictions and monitor API usage.

Run evaluations with framework/.venv/bin/python framework/run_evals.py --repeat 3. The checks are deterministic and case-specific, not a complete quality measure.
