# Bosch Product Assistant

A LangChain agentic product catalog assistant built with Python, SQLite, and Streamlit. It supports product search, comparisons, compatibility and replacement questions, plus an evaluation dashboard.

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

Deploy on Streamlit Community Cloud using framework/streamlit_app_langchain.py and Python 3.12. Add OPENAI_API_KEY in Streamlit Secrets. Hosting may be free; OpenAI API requests are separately billed. Use viewer restrictions and monitor API usage for a public demo.

Run evaluations with framework/.venv/bin/python framework/run_evals.py --repeat 3. The checks are deterministic and case-specific, not a complete quality measure.
