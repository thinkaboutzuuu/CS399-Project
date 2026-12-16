# LTC Dashboard frontend (React + Vite)

## Run it
Requires a current Node.js LTS release. Run from the project root.

    npm --prefix frontend ci
    npm --prefix frontend run build
    initial_design/.venv/bin/python dashboard_server.py --offline

Open [the dashboard](http://127.0.0.1:8000/). The Python server serves the build and API together. When editing React, you can run `npm --prefix frontend run dev` in a second terminal and open Vite's URL for hot reload. Rebuild after editing to see those changes on port 8000. The icons and avatar are bundled under `public/figma/`.

Commit `public/figma/` after downloading. If the links have expired, export the
icons from Figma using the file names in `scripts/download-assets.mjs`.

## Connect the Python model
`dashboard_server.py` is in the project root, next to `frontend/` and `initial_design/`.
Run it from the root after setting up the [Python environment](../README.md#run-the-dashboard).

    initial_design/.venv/bin/python dashboard_server.py
    initial_design/.venv/bin/python dashboard_server.py --offline
    initial_design/.venv/bin/python dashboard_server.py --live

Gemini is the default live provider. Both setup guides cover creating an API key, loading it in your terminal, and verifying your first live answer. [Gemini setup](../README.md#run-the-dashboard) · [Cohere setup](../README.md#run-live-with-cohere)

The default model is
`gemini-3.8-flash`. Set `GEMINI_MODEL` to select another model, or use
`--live --provider cohere` with `COHERE_API_KEY`. API keys belong in the server terminal.
The dashboard identifies the provider when it produces the answer. [Gemini model documentation](https://aistudio.google.com/docs/models/gemini-3.8-flash)
It defaults to `data/cihi_ltc_with_hl.xlsx` and uses the small `data/synthetic_rates.csv` sample if the workbook is absent. The startup lines identify the dataset and mode. [Run the two dataset variants](../README.md#compare-the-ltc-datasets)

Flow: ask bar, Vite proxy, dashboard_server.py, `run()` in initial_design, General Results.
The dashboard recaps earlier requests and panel selections with each new question, following the paper's Snowball approach. It includes recent answers for reference and sends the selected panel with the question that produced it. Conversation history survives a reload in the same tab. Common place, year, and highest or lowest year follow-ups can use the local data. [Snowball experiment, section 7.1](https://arxiv.org/pdf/2505.06120)
The cards show the answer headline, the graph, a key figure, the evidence table and
the limitations, built from what the model returned. The API also serves graph PNGs
from `initial_design/graphs/` at `/api/graphs/<name>`.
Local development only: the API has no login.

## Where things are
- `src/pages/Dashboard.jsx`: layout and query state
- `src/api.js`: calls to the Python API
- `src/components/`: components and their CSS
- `src/styles/tokens.css`: colors and spacing

`AreaChart.jsx`, `GraphWidget.jsx` and `StatCard.jsx` are kept for when the
backend returns chart and analysis data. They aren't used right now.
