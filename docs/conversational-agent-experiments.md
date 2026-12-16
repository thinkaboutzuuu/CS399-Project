# Conversational CIHI dashboard experiment plan

**Status** — The dashboard recaps all prior user requests and panel selections with each new question. It includes the latest four exchanges for answer text and keeps the conversation in the browser tab across reloads. Local replies cover greetings and common place, year, and highest or lowest year follow-ups. Automated checks cover the recap, selected-panel routing, and benchmark follow-ups. Live Cohere behavior still needs an end-to-end run.

## Original behavior

The exact reply to “hi” appears in `initial_design/questions.py`, in `local_cihi_request`. A message with no matched indicator can trigger that clarification in offline mode or after a failed live run. The wording points to the local path. It cannot establish whether Cohere was called earlier in that particular request.

The live coordinator can assign work. Contributors can choose evidence tools, endorse findings and publish text with a graph. Every request starts with a fresh blackboard. The dashboard sends the current question and optional card context. The server currently ignores that context, receives no earlier turns and labels the mode from the configured API key. To investigate a specific run, inspect its actual blackboard actions and final answer.

## Proposed changes

1. Give the live coordinator a direct conversational response option. Let it decide whether a message needs an answer, a tool or clarification. Greetings and thanks should take at most one successful model request and zero dataset reads. Questions containing a greeting and a data request should still reach the evidence tools.
2. Carry a bounded set of recent questions, answers and artifact references within a dashboard conversation. Let a follow-up refer to a selected chart or a previously named home. Treat previous wording as context and verify new findings against the CSV. Start a fresh conversation with empty history.
3. Return the actual answer source alongside the text and artifacts. Distinguish a model reply, an offline reply, and a local answer after a failed live attempt. Keep provider diagnostics in the trace. Render the chart and evidence when the turn produces them, and give a greeting a text-only presentation.
4. Keep a small offline response for greetings and capability questions. If context or data is insufficient, ask for the particular missing detail. Continue using the tested CIHI tools for rates and fiscal years.

## Experiments and acceptance criteria

| Input | What to verify |
| --- | --- |
| “Hi”; “Thanks”; “What can I ask you?” | Natural, relevant replies. No indicator clarification, chart, or evidence lookup. Record which component answered. |
| “Hi, chart pain in Ontario over time.” | Uses the Ontario experiencing-pain series, returns annual evidence and a readable chart. The greeting does not swallow the task. |
| Follow the Ontario chart with “What about Canada?” | Reuses the indicator and intended comparison period, checks the national rows, and labels the result Canada. A fresh session asking the same follow-up requests context. |
| Select a chart, then ask “Which year was lowest?” | Resolves the chart and reports the minimum from its underlying observations. |
| Ask the Trilogy physical-functioning question during a simulated Cohere 429 | Shows the two sets of facility rates and a chart from local CIHI evidence. The recorded answer source reflects recovery. |
| Ask for an unsupported resident-level conclusion | Explains the limits of the available group rates. The conversational path cannot bypass evidence review by phrasing a data claim without numbers. |

Run the existing Python suite and frontend build first. Exercise the new paths offline and with scripted model calls, then run the same prompts with a live Cohere key. Record the answer source, model-call count, tool calls, evidence rows, graph filename and whether the displayed answer meets each criterion. A replay can verify plumbing. Only a live run can show whether Cohere actually chooses the intended action for a new phrasing.
