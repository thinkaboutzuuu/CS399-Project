# LTC Dashboard frontend (React + Vite)

## Run it
Requires a current Node.js LTS release. Run from the project root.

    npm --prefix frontend ci
    npm --prefix frontend run dev

Keep `dashboard_server.py` running in a second terminal. The icons and avatar are bundled under `public/figma/`.

Commit `public/figma/` after downloading. If the links have expired, export the
icons from Figma using the file names in `scripts/download-assets.mjs`.

## Connect the Python model
`dashboard_server.py` is in the project root, next to `frontend/` and `initial_design/`.
Run it from the root after setting up the [Python environment](../README.md#run-the-dashboard).

    initial_design/.venv/bin/python dashboard_server.py
    initial_design/.venv/bin/python dashboard_server.py --offline
    initial_design/.venv/bin/python dashboard_server.py --live

Set `COHERE_API_KEY` in that terminal first. Never put the key in React.
It reads `cihi.csv` from the root when present, otherwise the small
`synthetic_rates.csv` sample. The startup lines say which data and mode are in use.

Flow: ask bar, Vite proxy, dashboard_server.py, `run()` in initial_design, General Results.
Only the question is sent to the model. Selected-card context is not used yet.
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
