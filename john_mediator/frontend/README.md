# LTC Dashboard frontend (React + Vite)

## Run it
Requires a current Node.js LTS release.

    cd frontend
    npm install
    npm run assets   # downloads icons and avatar; links expire 7 days after 2026-11-30
    npm run dev    # keep server.py running in a second terminal

Commit `public/figma/` after downloading. If the links have expired, export the
icons from Figma using the file names in `scripts/download-assets.mjs`.

## Connect the Python pipeline
Copy `backend/server.py` next to `demo.py` and `mediation.py`. In that folder,
using the virtual environment your demo script creates:

    .venv/bin/python server.py

Add `--live` for Cohere answers, and `--rewrite model` for model rewriting.
Both need `COHERE_API_KEY` exported in that terminal. Never put the key in React.

Flow: ask bar, Vite proxy, server.py, run_route("mediated"), General Results.
Without `--live`, the answer is the first 20 words of the selected document,
whatever the question says. The setup is for local development only (`npm run dev`).

## Where things are
- `src/pages/Dashboard.jsx`: layout and query state
- `src/api.js`: calls to the Python API
- `src/components/`: components and their CSS
- `src/styles/tokens.css`: colors and spacing

`AreaChart.jsx`, `GraphWidget.jsx` and `StatCard.jsx` are kept for when the
backend returns chart and analysis data. They aren't used right now.
